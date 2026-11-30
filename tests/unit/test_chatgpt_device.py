"""Codex's device-code protocol and its client-specific pieces (PRD-268 section 17).

Scripted answers only: nothing here contacts OpenAI, and nothing was captured from it. The
shapes are Codex's source (``codex-rs/login``) as the repository owner relayed it.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from agenthicc.providers.chatgpt import device, gate, oauth
from agenthicc.providers.chatgpt.errors import (
    ChatGPTAuthError,
    ChatGPTInferenceNotWiredError,
    ChatGPTLoginError,
)
from agenthicc.providers.chatgpt.state import (
    DEVICE_LOGIN_COMMAND,
    LOGIN_COMMAND,
    ChatGPTSignIn,
    chatgpt_status,
    login_command,
    store_for_home,
)
from agenthicc.providers.chatgpt.store import ChatGPTRecord

ENDPOINTS = oauth.ChatGPTEndpoints.for_issuer("https://auth.openai.com")
REFRESH = "refresh-token-value-0123456789"


def _jwt(payload: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(payload)}.signature-bytes"


ID_TOKEN = _jwt({"https://api.openai.com/auth": {"chatgpt_account_id": "acct-123"}})
ACCESS = _jwt({"exp": 2_000_003_600})


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _no_sleep(_: float) -> None:
    return None


def _device() -> device.DeviceCode:
    return device.DeviceCode("dev-1", "CODE", 5.0, "https://auth.openai.com/codex/device")


# -- the protocol -----------------------------------------------------------------------


async def test_the_user_code_request_matches_codex_and_accepts_a_string_interval() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"device_auth_id": "dev-1", "usercode": "ABCD-EFGH", "interval": "7"}
        )

    async with _client(handler) as client:
        code = await device.request_device_code(client, ENDPOINTS)
    assert str(seen[0].url) == "https://auth.openai.com/api/accounts/deviceauth/usercode"
    assert json.loads(seen[0].content) == {"client_id": "app_EMoamEEZ73f0CkXaXp7hrann"}
    assert code.user_code == "ABCD-EFGH" and code.interval_s == 7.0
    assert code.verification_url == "https://auth.openai.com/codex/device"
    assert "dev-1" not in repr(code)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("7", 7.0),
        (" 3 ", 3.0),
        (9, 9.0),
        (2.5, 2.5),
        (0, 1.0),
        ("0", 1.0),
        ("x", 5.0),
        (None, 5.0),
        (True, 5.0),
    ],
)
def test_the_interval_is_read_as_a_string_or_a_number_and_floored(
    value: object, expected: float
) -> None:
    assert device.parse_interval(value) == expected


async def test_a_404_on_the_user_code_endpoint_says_device_login_is_not_enabled() -> None:
    async with _client(lambda _: httpx.Response(404)) as client:
        with pytest.raises(ChatGPTLoginError, match="not enabled") as raised:
            await device.request_device_code(client, ENDPOINTS)
    assert raised.value.code == "device_not_enabled"


async def test_other_user_code_failures_name_the_status_and_openai_code_only() -> None:
    body = {"error": {"code": "rate_limited", "message": "secret-ish detail"}}
    async with _client(lambda _: httpx.Response(429, json=body)) as client:
        with pytest.raises(ChatGPTLoginError) as raised:
            await device.request_device_code(client, ENDPOINTS)
    assert "HTTP 429" in str(raised.value) and "rate_limited" in str(raised.value)
    assert "secret-ish" not in str(raised.value)
    async with _client(lambda _: httpx.Response(200, json={"device_auth_id": "x"})) as client:
        with pytest.raises(ChatGPTLoginError, match="no device id or user code"):
            await device.request_device_code(client, ENDPOINTS)


async def test_polling_waits_on_403_and_404_then_exchanges_the_code() -> None:
    polls = 0
    sleeps: list[float] = []
    exchange: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        path = request.url.path
        if path.endswith("/deviceauth/token"):
            polls += 1
            assert json.loads(request.content) == {"device_auth_id": "dev-1", "user_code": "CODE"}
            if polls == 1:
                return httpx.Response(403)
            if polls == 2:
                return httpx.Response(404)
            return httpx.Response(
                200,
                json={
                    "authorization_code": "auth-code",
                    "code_challenge": "c",
                    "code_verifier": "ver",
                },
            )
        assert path == "/oauth/token"
        exchange.update(parse_qs(request.content.decode()))
        return httpx.Response(
            200, json={"access_token": ACCESS, "refresh_token": REFRESH, "id_token": ID_TOKEN}
        )

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async with _client(handler) as client:
        tokens = await device.complete_device_login(
            client, _device(), ENDPOINTS, sleep=sleep, now=lambda: 2_000_000_000.0
        )
    assert polls == 3 and sleeps == [5.0, 5.0]
    assert (tokens.access_token, tokens.refresh_token, tokens.id_token) == (
        ACCESS,
        REFRESH,
        ID_TOKEN,
    )
    assert exchange == {
        "grant_type": ["authorization_code"],
        "code": ["auth-code"],
        "redirect_uri": ["https://auth.openai.com/deviceauth/callback"],
        "client_id": ["app_EMoamEEZ73f0CkXaXp7hrann"],
        "code_verifier": ["ver"],
    }
    # Codex's token response carries no expires_in: the access token's own exp gives it.
    assert tokens.expires_in == 3600


async def test_polling_gives_up_at_the_deadline_and_never_sleeps_past_it() -> None:
    now = [0.0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    slow = device.DeviceCode("dev-1", "CODE", 60.0, "https://auth.openai.com/codex/device")
    async with _client(lambda _: httpx.Response(403)) as client:
        with pytest.raises(ChatGPTLoginError, match="expired") as raised:
            await device.await_approval(
                client, slow, ENDPOINTS, sleep=sleep, clock=lambda: now[0], max_wait_s=130.0
            )
    assert raised.value.code == "device_code_expired"
    assert now[0] == 130.0


async def test_a_network_blip_while_waiting_is_tolerated() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("blip", request=request)
        return httpx.Response(
            200, json={"authorization_code": "a", "code_challenge": "c", "code_verifier": "v"}
        )

    async with _client(handler) as client:
        approval = await device.await_approval(client, _device(), ENDPOINTS, sleep=_no_sleep)
    assert calls == 2 and approval.authorization_code == "a"
    assert repr(approval) == "DeviceApproval()"  # neither secret is in the repr


async def test_a_polling_error_other_than_pending_ends_the_sign_in() -> None:
    async with _client(lambda _: httpx.Response(500)) as client:
        with pytest.raises(ChatGPTLoginError, match="HTTP 500"):
            await device.await_approval(client, _device(), ENDPOINTS, sleep=_no_sleep)


async def test_an_approval_without_the_code_or_verifier_is_malformed() -> None:
    async with _client(lambda _: httpx.Response(200, json={"authorization_code": "a"})) as client:
        with pytest.raises(ChatGPTLoginError, match="lacked the authorization code"):
            await device.await_approval(client, _device(), ENDPOINTS, sleep=_no_sleep)


async def test_a_refused_exchange_names_the_status_and_code() -> None:
    approval = device.DeviceApproval("a", "v")
    body = {"error": "invalid_grant"}
    async with _client(lambda _: httpx.Response(400, json=body)) as client:
        with pytest.raises(ChatGPTLoginError, match=r"HTTP 400 \(invalid_grant\)"):
            await device.exchange_approval(client, approval, ENDPOINTS)


async def test_an_exchange_without_any_expiry_is_malformed_and_stores_nothing() -> None:
    approval = device.DeviceApproval("a", "v")
    opaque = {"access_token": "opaque", "refresh_token": REFRESH, "id_token": ID_TOKEN}
    async with _client(lambda _: httpx.Response(200, json=opaque)) as client:
        with pytest.raises(ChatGPTAuthError, match="expires_in"):
            await device.exchange_approval(client, approval, ENDPOINTS)


def test_the_account_id_comes_from_the_id_token_claim() -> None:
    assert device.account_id_of(ID_TOKEN) == "acct-123"
    assert device.account_id_of("not-a-jwt") == ""
    assert device.account_id_of(_jwt({"sub": "x"})) == ""


# -- Codex's endpoints and client ---------------------------------------------------------


def test_codex_endpoints_hang_off_the_issuer() -> None:
    assert ENDPOINTS.device_usercode == "https://auth.openai.com/api/accounts/deviceauth/usercode"
    assert ENDPOINTS.device_poll == "https://auth.openai.com/api/accounts/deviceauth/token"
    assert ENDPOINTS.device_callback == "https://auth.openai.com/deviceauth/callback"
    assert ENDPOINTS.device_page == "https://auth.openai.com/codex/device"
    assert ENDPOINTS.codex_token == "https://auth.openai.com/oauth/token"
    assert ENDPOINTS.token == "https://auth.openai.com/api/accounts/oauth/token"


def test_only_codexs_client_id_is_a_device_client() -> None:
    assert oauth.is_device_client(oauth.CODEX_CLIENT_ID)
    assert not oauth.is_device_client(oauth.DYNAMIC_CLIENT_ID)
    assert not oauth.is_device_client("oaiapp_fake1")
    assert oauth.grants_plan_usage(oauth.CODEX_CLIENT_ID, ())
    assert not oauth.grants_plan_usage("oaiapp_fake1", ("openid",))
    assert oauth.grants_plan_usage("oaiapp_fake1", ("openid", oauth.PLAN_SCOPE))


def test_terminal_refresh_failures_depend_on_the_client() -> None:
    codex, siwc = oauth.CODEX_CLIENT_ID, "oaiapp_fake1"
    for code in ("refresh_token_expired", "refresh_token_reused", "refresh_token_invalidated"):
        assert oauth.is_terminal_refresh_failure(codex, 400, code)
        assert oauth.is_terminal_refresh_failure(siwc, 400, code)
    assert oauth.is_terminal_refresh_failure(codex, 401, "")  # Codex: every 401 is permanent
    assert not oauth.is_terminal_refresh_failure(siwc, 401, "")
    assert not oauth.is_terminal_refresh_failure(codex, 500, "")
    assert not oauth.is_terminal_refresh_failure(codex, 429, "")


async def test_the_refresh_request_is_codexs_json_for_codex_and_the_form_for_siwc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str, dict[str, str]]] = []

    async def fake_json(url: str, data: dict[str, str], **_: object) -> oauth.FormResponse:
        sent.append(("json", url, dict(data)))
        return oauth.FormResponse(200, {})

    async def fake_form(url: str, data: dict[str, str], **_: object) -> oauth.FormResponse:
        sent.append(("form", url, dict(data)))
        return oauth.FormResponse(200, {})

    monkeypatch.setattr(oauth, "post_json", fake_json)
    monkeypatch.setattr(oauth, "post_form", fake_form)
    await oauth.refresh_tokens(ENDPOINTS, client_id=oauth.CODEX_CLIENT_ID, refresh_token="rt")
    await oauth.refresh_tokens(ENDPOINTS, client_id="oaiapp_fake1", refresh_token="rt")
    assert sent[0] == (
        "json",
        "https://auth.openai.com/oauth/token",
        {"client_id": oauth.CODEX_CLIENT_ID, "grant_type": "refresh_token", "refresh_token": "rt"},
    )
    assert "resource" not in sent[0][2]
    assert sent[1][0] == "form" and sent[1][1] == ENDPOINTS.token
    assert sent[1][2]["resource"] == oauth.RESOURCE


def test_expiry_is_read_from_the_access_token_only_when_asked() -> None:
    body: dict[str, object] = {"access_token": ACCESS, "refresh_token": "r"}
    parsed = oauth.parse_token_response(body, expiry_from_token=True, now=lambda: 2_000_000_000.0)
    assert parsed.expires_in == 3600 and parsed.scopes == ()
    with pytest.raises(ChatGPTAuthError, match="expires_in"):
        oauth.parse_token_response(body)
    explicit = {**body, "expires_in": 120}
    assert oauth.parse_token_response(explicit, expiry_from_token=True).expires_in == 120
    expired = {"access_token": _jwt({"exp": 5}), "refresh_token": "r"}
    assert oauth.parse_token_response(expired, expiry_from_token=True).expires_in == 1


# -- how a Codex record is told apart -----------------------------------------------------


def _record(client_id: str, **changes: object) -> ChatGPTRecord:
    fields: dict[str, object] = {
        "email": "a@example.com",
        "issuer": "https://auth.openai.com",
        "subject": "sub",
        "client_id": client_id,
        "ext_agent_host_id": "urn:uuid:00000000-0000-0000-0000-000000000000",
        "id_token": "i",
        "access_token": "a",
        "refresh_token": "r",
        "token_type": "Bearer",
        "expires_in": 3600,
        "scopes": (),
        "saved_at": 1.0,
    }
    return ChatGPTRecord(**{**fields, **changes})  # type: ignore[arg-type]


def test_a_record_is_a_device_record_by_its_client_id_alone() -> None:
    assert _record(oauth.CODEX_CLIENT_ID).is_device_code
    assert not _record("oaiapp_fake1").is_device_code
    # The disk form has no marker field: a record written before this sign-in existed loads
    # unchanged, and the client id is the only thing that can say which protocol applies.
    assert "device" not in " ".join(_record(oauth.CODEX_CLIENT_ID).to_json())
    assert ChatGPTRecord.from_json(_record("oaiapp_fake1").to_json()) == _record("oaiapp_fake1")


def test_login_commands_follow_the_account() -> None:
    assert login_command(oauth.CODEX_CLIENT_ID) == DEVICE_LOGIN_COMMAND
    assert login_command("oaiapp_fake1") == LOGIN_COMMAND
    assert DEVICE_LOGIN_COMMAND == "agenthicc provider login chatgpt --device-code"


# -- the refusal: fail closed while no inference route exists --------------------------------


def test_a_device_record_is_not_usable_while_the_route_gate_is_closed(tmp_path: Path) -> None:
    store = store_for_home(tmp_path)
    store.save(_record(oauth.CODEX_CLIENT_ID))
    store.set_active(oauth.CODEX_CLIENT_ID)
    status = chatgpt_status(store)
    assert status.state is ChatGPTSignIn.INFERENCE_NOT_WIRED and not status.usable
    assert status.device_code and status.login_command == DEVICE_LOGIN_COMMAND
    assert gate.DEVICE_CODE_PROBE_COMMAND in status.reason
    assert "not known which endpoint" in status.reason


def test_a_siwc_record_is_unaffected_by_the_route_gate(tmp_path: Path) -> None:
    store = store_for_home(tmp_path)
    store.save(_record("oaiapp_fake1", scopes=("openid", oauth.PLAN_SCOPE)))
    store.set_active("oaiapp_fake1")
    assert chatgpt_status(store).state is ChatGPTSignIn.SIGNED_IN


def test_the_gate_is_closed_in_this_build() -> None:
    assert gate.DEVICE_CODE_INFERENCE_WIRED is False


def test_the_refusal_names_the_probe_and_survives_the_error_length_bound() -> None:
    from agenthicc.providers.chatgpt.errors import MAX_MESSAGE_CHARS

    assert len(gate.DEVICE_CODE_INFERENCE_REFUSAL) <= MAX_MESSAGE_CHARS
    assert str(ChatGPTInferenceNotWiredError()) == gate.DEVICE_CODE_INFERENCE_REFUSAL
    assert "scripts/chatgpt_device_probe.py" in gate.DEVICE_CODE_INFERENCE_REFUSAL


def test_the_llm_config_of_a_device_account_is_refused_with_the_probe_command(
    tmp_path: Path,
) -> None:
    from agenthicc.providers.chatgpt.policy import chatgpt_credentials

    store = store_for_home(tmp_path)
    store.save(_record(oauth.CODEX_CLIENT_ID))
    store.set_active(oauth.CODEX_CLIENT_ID)
    with pytest.raises(ChatGPTInferenceNotWiredError) as raised:
        chatgpt_credentials(tmp_path)
    assert raised.value.code == "inference_not_wired"
    assert "scripts/chatgpt_device_probe.py" in str(raised.value)


def test_preflight_reports_a_device_account_as_missing_with_the_probe_as_the_fix(
    tmp_path: Path,
) -> None:
    from agenthicc.runners.preflight import CredentialKind, _chatgpt_state

    store = store_for_home(tmp_path)
    store.save(_record(oauth.CODEX_CLIENT_ID))
    store.set_active(oauth.CODEX_CLIENT_ID)
    state = _chatgpt_state(tmp_path)
    assert state.kind is CredentialKind.MISSING and not state.usable
    assert gate.DEVICE_CODE_PROBE_COMMAND in state.fix
    assert "no inference route" in state.detail
