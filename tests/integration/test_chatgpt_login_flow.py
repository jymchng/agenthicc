"""The ChatGPT sign-in against a fake SIWC server (PRD-268 acceptance criteria 1 to 3)."""

from __future__ import annotations

import asyncio
import socket
import stat
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.errors import (
    ChatGPTExtraMissingError,
    ChatGPTLoginError,
)
from agenthicc.providers.chatgpt.login import ChatGPTLogin, LoginResult
from agenthicc.providers.chatgpt.store import ChatGPTStore
from tests.chatgpt_fake_server import PLAN_SCOPE, FakeSIWC, fake_siwc  # noqa: F401

pytestmark = pytest.mark.integration


class Browser:
    """Stands in for the user's browser: follows the authorize URL, redirect included."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.listener_was_bound: list[bool] = []
        self._tasks: list[asyncio.Task[None]] = []

    def open(self, url: str) -> None:
        self.urls.append(url)
        redirect = parse_qs(urlsplit(url).query)["redirect_uri"][0]
        port = urlsplit(redirect).port
        assert port is not None
        with socket.socket() as probe:
            probe.settimeout(2)
            self.listener_was_bound.append(probe.connect_ex(("127.0.0.1", port)) == 0)
        self._tasks.append(asyncio.get_running_loop().create_task(self._follow(url)))

    async def _follow(self, url: str) -> None:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            await client.get(url)


def make_login(
    store: ChatGPTStore,
    server: FakeSIWC,
    browser: Browser | None,
    *,
    read_pasted_url: Callable[[], Awaitable[str]] | None = None,
    timeout_s: float = 20.0,
    announced: list[str] | None = None,
) -> ChatGPTLogin:
    return ChatGPTLogin(
        store,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(server.issuer),
        open_browser=browser.open if browser is not None else None,
        announce=announced.append if announced is not None else (lambda _text: None),
        read_pasted_url=read_pasted_url,
        callback_timeout_s=timeout_s,
    )


def assert_nothing_usable(store: ChatGPTStore) -> None:
    assert store.active_client_id() is None
    for client_id in store.client_ids():
        record = store.load(client_id)
        assert record is not None and not record.has_tokens and not record.access_token


async def test_prd268_login_flow_against_fake_server(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path / "chatgpt")
    browser = Browser()
    result = await make_login(store, fake_siwc, browser).run(
        new_account=False, background_consent=True
    )

    assert isinstance(result, LoginResult)
    assert result.client_id == "oaiapp_fake1"
    assert (result.email, result.subject) == ("person@example.com", "user-123")
    assert result.plan_usage_enabled and result.background_consent

    # Dynamic registration: the first sign-in used the dynamic client id and the host id.
    (authorize,) = fake_siwc.authorize_requests
    assert authorize["client_id"] == "dynamic_agent_client"
    assert authorize["agent_name_hint"] == "agenthicc"
    assert authorize["ext_agent_host_id"] == store.host_id()
    assert authorize["code_challenge_method"] == "S256"
    assert authorize["resource"] == "https://api.openai.com/v1"
    assert authorize["scope"].split() == list(oauth.SCOPES)

    # The exchange used the issued client id, the same redirect URI and the resource.
    (exchange,) = fake_siwc.token_requests
    assert exchange["client_id"] == "oaiapp_fake1"
    assert exchange["redirect_uri"] == authorize["redirect_uri"]
    assert exchange["resource"] == "https://api.openai.com/v1"
    assert exchange["grant_type"] == "authorization_code"

    record = store.load("oaiapp_fake1")
    assert record is not None and store.active_client_id() == "oaiapp_fake1"
    assert record.access_token.startswith("at-")
    assert record.refresh_token.startswith("rt-") and record.id_token
    assert (record.issuer, record.subject, record.email) == (
        fake_siwc.issuer,
        "user-123",
        "person@example.com",
    )
    assert record.scopes == oauth.SCOPES and record.plan_usage_enabled
    assert record.background_consent and record.ext_agent_host_id == store.host_id()
    if sys.platform != "win32":
        assert stat.S_IMODE(store.record_path("oaiapp_fake1").stat().st_mode) == 0o600
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in repr(result)


async def test_prd268_listener_is_bound_before_the_browser_opens_and_uses_loopback(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    browser = Browser()
    await make_login(store, fake_siwc, browser).run(new_account=False, background_consent=False)
    assert browser.listener_was_bound == [True]
    for request in fake_siwc.authorize_requests:
        redirect = urlsplit(request["redirect_uri"])
        assert redirect.scheme == "http" and redirect.hostname == "127.0.0.1"
        assert redirect.path == "/auth/callback" and "localhost" not in request["redirect_uri"]


async def test_prd268_background_consent_defaults_to_no(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    result = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    record = store.load(result.client_id)
    assert record is not None and record.background_consent is False


async def test_prd268_issued_client_id_is_saved_before_the_exchange(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    fake_siwc.token_failures.append((503, {"error": "server_error"}))
    with pytest.raises(ChatGPTLoginError):
        await make_login(store, fake_siwc, Browser()).run(
            new_account=False, background_consent=True
        )
    saved = store.load("oaiapp_fake1")
    assert saved is not None and not saved.has_tokens and saved.plan_usage_enabled is False
    assert saved.ext_agent_host_id == store.host_id()
    assert_nothing_usable(store)


@pytest.mark.parametrize(
    ("knob", "value", "fragment"),
    [
        ("callback_state_override", "forged", "did not match"),
        ("callback_error", "access_denied", "cancelled"),
        ("callback_error", "server_error", "server_error"),
        ("id_token_nonce", "wrong-nonce", "nonce"),
        ("sign_with_other_key", True, "signature"),
        ("id_token_audience", "oaiapp_other", "audience"),
        ("id_token_issuer", "https://evil.example", "issuer"),
        ("id_token_expiry_offset_s", -7200.0, "expired"),
    ],
)
async def test_prd268_each_login_failure_is_one_bounded_line_and_stores_nothing_usable(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    knob: str,
    value: object,
    fragment: str,
) -> None:
    store = ChatGPTStore(tmp_path)
    setattr(fake_siwc, knob, value)
    with pytest.raises(ChatGPTLoginError) as raised:
        await make_login(store, fake_siwc, Browser()).run(
            new_account=False, background_consent=True
        )
    message = str(raised.value)
    assert fragment in message.lower()
    assert "\n" not in message and len(message) <= 240
    assert_nothing_usable(store)


async def test_prd268_missing_plan_scope_keeps_identity_and_disables_plan_usage(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    fake_siwc.granted_scopes = tuple(scope for scope in oauth.SCOPES if scope != PLAN_SCOPE)
    result = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=True
    )
    assert result.plan_usage_enabled is False and result.subject == "user-123"
    record = store.load(result.client_id)
    assert record is not None and record.plan_usage_enabled is False
    assert PLAN_SCOPE not in record.scopes and record.email == "person@example.com"


async def test_prd268_reauthorization_reuses_the_client_and_sends_the_id_token_hint(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    first = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    before = store.load(first.client_id)
    assert before is not None
    second = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=True
    )
    assert second.client_id == first.client_id
    again = fake_siwc.authorize_requests[1]
    assert again["client_id"] == first.client_id
    assert again["id_token_hint"] == before.id_token
    assert "agent_name_hint" not in again
    after = store.load(first.client_id)
    assert after is not None and after.background_consent is True
    assert after.refresh_token != before.refresh_token
    assert store.client_ids() == (first.client_id,)


async def test_prd268_a_different_client_id_on_reauthorization_is_rejected(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    first = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    saved = store.load(first.client_id)
    fake_siwc.callback_client_id = "oaiapp_impostor"
    with pytest.raises(ChatGPTLoginError) as raised:
        await make_login(store, fake_siwc, Browser()).run(
            new_account=False, background_consent=False
        )
    assert raised.value.code == "client_id"
    assert store.load(first.client_id) == saved
    assert store.client_ids() == (first.client_id,)


async def test_prd268_new_account_registers_a_new_client_and_keeps_the_old_record(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    first = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    saved = store.load(first.client_id)
    second = await make_login(store, fake_siwc, Browser()).run(
        new_account=True, background_consent=False
    )
    assert second.client_id != first.client_id
    assert fake_siwc.authorize_requests[1]["client_id"] == "dynamic_agent_client"
    assert store.load(first.client_id) == saved
    assert store.active_client_id() == second.client_id
    assert set(store.client_ids()) == {first.client_id, second.client_id}


async def test_prd268_invalid_grant_on_a_first_exchange_restarts_once_with_the_issued_client(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    fake_siwc.token_failures.append((400, {"error": "invalid_grant"}))
    result = await make_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    assert [r["client_id"] for r in fake_siwc.authorize_requests] == [
        "dynamic_agent_client",
        result.client_id,
    ]
    assert "agent_name_hint" not in fake_siwc.authorize_requests[1]
    assert len(fake_siwc.token_requests) == 2


async def test_prd268_a_second_invalid_grant_is_not_retried_again(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    fake_siwc.token_failures.extend([(400, {"error": "invalid_grant"})] * 2)
    with pytest.raises(ChatGPTLoginError) as raised:
        await make_login(store, fake_siwc, Browser()).run(
            new_account=False, background_consent=False
        )
    assert raised.value.code == "invalid_grant"
    assert len(fake_siwc.authorize_requests) == 2
    assert_nothing_usable(store)


async def test_prd268_no_browser_accepts_the_pasted_callback_url(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    announced: list[str] = []

    async def paste() -> str:
        for _ in range(100):
            if announced:
                break
            await asyncio.sleep(0.02)
        url = announced[0].split("visit:\n  ", 1)[1]
        async with httpx.AsyncClient(follow_redirects=False) as client:
            response = await client.get(url)
        return response.headers["location"]

    result = await make_login(
        store, fake_siwc, None, read_pasted_url=paste, announced=announced
    ).run(new_account=False, background_consent=False)
    assert store.active_client_id() == result.client_id


async def test_prd268_a_pasted_url_that_is_not_the_loopback_redirect_is_asked_for_again(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    announced: list[str] = []
    answers = ["https://example.com/steal?code=x"]

    async def paste() -> str:
        for _ in range(100):
            if announced:
                break
            await asyncio.sleep(0.02)
        if answers:
            return answers.pop()
        url = announced[0].split("visit:\n  ", 1)[1]
        async with httpx.AsyncClient(follow_redirects=False) as client:
            return (await client.get(url)).headers["location"]

    await make_login(store, fake_siwc, None, read_pasted_url=paste, announced=announced).run(
        new_account=False, background_consent=False
    )
    assert any("Paste the full" in line for line in announced)


async def test_prd268_login_times_out_and_closes_the_listener(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    announced: list[str] = []
    with pytest.raises(ChatGPTLoginError) as raised:
        await make_login(store, fake_siwc, None, timeout_s=0.2, announced=announced).run(
            new_account=False, background_consent=False
        )
    assert raised.value.code == "timeout"
    url = announced[0].split("visit:\n  ", 1)[1]
    port = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).port
    assert port is not None
    with socket.socket() as probe:
        probe.settimeout(2)
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    assert_nothing_usable(store)


async def test_prd268_login_without_the_extra_fails_closed_and_stores_no_tokens(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ChatGPTStore(tmp_path)
    monkeypatch.setitem(sys.modules, "jwt", None)
    with pytest.raises(ChatGPTExtraMissingError):
        await make_login(store, fake_siwc, Browser()).run(
            new_account=False, background_consent=True
        )
    assert_nothing_usable(store)


async def test_prd268_the_host_id_is_stable_across_sign_ins(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    await make_login(store, fake_siwc, Browser()).run(new_account=False, background_consent=False)
    await make_login(store, fake_siwc, Browser()).run(new_account=True, background_consent=False)
    assert len({request["ext_agent_host_id"] for request in fake_siwc.authorize_requests}) == 1
