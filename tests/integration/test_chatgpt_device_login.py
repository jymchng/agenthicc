"""Codex's device-code sign-in, refresh and refusal against a fake server (PRD-268 section 17).

The fake server (``tests/chatgpt_fake_server.py``) reproduces Codex's protocol as its source
writes it. Nothing here was run against OpenAI.
"""

from __future__ import annotations

import asyncio
import stat
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agenthicc.cli.commands import provider as provider_commands
from agenthicc.cli.context import CLIContext
from agenthicc.providers.chatgpt import gate, oauth
from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials, logout
from agenthicc.providers.chatgpt.device import ChatGPTDeviceLogin, account_id_of
from agenthicc.providers.chatgpt.errors import (
    ChatGPTAuthError,
    ChatGPTInferenceNotWiredError,
    ChatGPTLoginError,
    ChatGPTReauthenticationRequired,
    ChatGPTRefreshError,
)
from agenthicc.providers.chatgpt.login import LoginResult
from agenthicc.providers.chatgpt.state import ChatGPTSignIn, chatgpt_status
from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore
from tests.chatgpt_fake_server import (
    CODEX_ACCOUNT_ID,
    CODEX_CLIENT_ID,
    FakeSIWC,
    fake_siwc,  # noqa: F401
)

pytestmark = pytest.mark.integration

#: A fixed "now" for the refresh tests; the fake's JWT expiry is real time, so records are
#: aged relative to the real clock instead.
CODEX = oauth.CODEX_CLIENT_ID


class Clock:
    """A fake monotonic clock that advances by exactly what the login sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_login(
    store: ChatGPTStore,
    server: FakeSIWC,
    clock: Clock,
    announced: list[str] | None = None,
    *,
    max_wait_s: float = 900.0,
) -> ChatGPTDeviceLogin:
    return ChatGPTDeviceLogin(
        store,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(server.issuer),
        announce=announced.append if announced is not None else (lambda _text: None),
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        max_wait_s=max_wait_s,
    )


def assert_nothing_stored(store: ChatGPTStore) -> None:
    assert store.active_client_id() is None
    assert store.client_ids() == ()


async def device_sign_in(store: ChatGPTStore, server: FakeSIWC) -> ChatGPTRecord:
    await make_login(store, server, Clock()).run(background_consent=True)
    record = store.load(CODEX)
    assert record is not None
    return record


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route gate open, to exercise refresh (a later change wires inference for real)."""
    monkeypatch.setattr(gate, "DEVICE_CODE_INFERENCE_WIRED", True)


# -- the sign-in -----------------------------------------------------------------------------


async def test_prd268_device_login_waits_through_pending_polls_then_stores_the_account(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    fake_siwc.device_pending_polls = 3
    store = ChatGPTStore(tmp_path / "chatgpt")
    clock = Clock()
    announced: list[str] = []
    result = await make_login(store, fake_siwc, clock, announced).run(background_consent=True)

    assert isinstance(result, LoginResult)
    assert result.client_id == CODEX_CLIENT_ID
    assert (result.email, result.subject) == ("person@example.com", "user-123")
    assert result.plan_usage_enabled and result.background_consent

    # Codex's requests: the user code asked for with Codex's client id, three pending polls
    # (403, 404, 403) then the approval, each poll sleeping the string interval.
    assert fake_siwc.device_usercode_requests == [{"client_id": CODEX_CLIENT_ID}]
    assert len(fake_siwc.device_poll_requests) == 4
    assert clock.sleeps == [1.0, 1.0, 1.0]
    (exchange,) = fake_siwc.codex_token_requests
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["client_id"] == CODEX_CLIENT_ID
    assert exchange["redirect_uri"] == f"{fake_siwc.issuer}/deviceauth/callback"
    assert "resource" not in exchange and not fake_siwc.token_requests  # not the SIWC endpoint

    # What the person sees: the page, the code, the unofficial notice; never a token.
    (message,) = announced
    assert f"{fake_siwc.issuer}/codex/device" in message and "ABCD-1234" in message
    assert "unofficial" in message and "stop" in message

    # What is stored: a Codex-client record, made active, owner-only, with the verified identity.
    record = store.load(CODEX)
    assert record is not None and store.active_client_id() == CODEX
    assert record.is_device_code and record.client_id == CODEX_CLIENT_ID
    assert (record.issuer, record.subject, record.email) == (
        fake_siwc.issuer,
        "user-123",
        "person@example.com",
    )
    assert record.plan_usage_enabled and record.background_consent
    assert record.scopes == () and record.earliest_refresh_at is None
    assert record.expires_in in range(3590, 3601)  # from the access token's exp
    assert record.ext_agent_host_id == store.host_id()
    assert account_id_of(record.id_token) == CODEX_ACCOUNT_ID  # the claim Codex routes by
    if sys.platform != "win32":
        assert stat.S_IMODE(store.record_path(CODEX).stat().st_mode) == 0o600
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in repr(result) and secret not in message


async def test_prd268_device_login_without_consent_stores_background_off(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    await make_login(store, fake_siwc, Clock()).run(background_consent=False)
    record = store.load(CODEX)
    assert record is not None and not record.background_consent


async def test_prd268_an_unapproved_code_expires_after_fifteen_minutes(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    fake_siwc.device_never_approved = True
    fake_siwc.device_interval = "30"
    store = ChatGPTStore(tmp_path)
    clock = Clock()
    with pytest.raises(ChatGPTLoginError, match="expired") as raised:
        await make_login(store, fake_siwc, clock).run(background_consent=False)
    assert raised.value.code == "device_code_expired"
    assert sum(clock.sleeps) == 900.0 and clock.sleeps[-1] <= 30.0
    assert fake_siwc.codex_token_requests == []
    assert_nothing_stored(store)


async def test_prd268_a_client_without_device_login_says_so_and_stores_nothing(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    fake_siwc.device_enabled = False
    store = ChatGPTStore(tmp_path)
    with pytest.raises(ChatGPTLoginError, match="not enabled"):
        await make_login(store, fake_siwc, Clock()).run(background_consent=False)
    assert_nothing_stored(store)


@pytest.mark.parametrize(
    ("knob", "value", "reason"),
    [
        ("id_token_audience", "dynamic_agent_client", "invalidaudience"),
        ("sign_with_other_key", True, "invalidsignature"),
        ("id_token_issuer", "https://evil.example", "invalidissuer"),
        ("id_token_expiry_offset_s", -3600.0, "expired"),
    ],
)
async def test_prd268_a_device_id_token_that_fails_verification_stores_nothing(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    knob: str,
    value: object,
    reason: str,
) -> None:
    setattr(fake_siwc, knob, value)
    store = ChatGPTStore(tmp_path)
    with pytest.raises(ChatGPTLoginError) as raised:
        await make_login(store, fake_siwc, Clock()).run(background_consent=True)
    assert raised.value.code == "id_token" and reason in str(raised.value).lower()
    assert_nothing_stored(store)


async def test_prd268_a_token_response_without_an_id_token_or_an_expiry_stores_nothing(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    fake_siwc.codex_omit_id_token = True
    with pytest.raises(ChatGPTLoginError, match="no ID token"):
        await make_login(store, fake_siwc, Clock()).run(background_consent=True)
    fake_siwc.codex_omit_id_token = False
    fake_siwc.codex_opaque_access_token = True  # nothing to read an expiry from
    with pytest.raises(ChatGPTAuthError, match="expires_in"):
        await make_login(store, fake_siwc, Clock()).run(background_consent=True)
    assert_nothing_stored(store)


async def test_prd268_an_explicit_expires_in_wins_over_the_access_token_exp(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    fake_siwc.codex_expires_in = 120
    store = ChatGPTStore(tmp_path)
    record = await device_sign_in(store, fake_siwc)
    assert record.expires_in == 120


async def test_prd268_a_network_failure_is_one_line_and_stores_nothing(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    login = make_login(store, fake_siwc, Clock())
    await fake_siwc.close()
    with pytest.raises(ChatGPTLoginError) as raised:
        await login.run(background_consent=False)
    assert raised.value.code == "network"
    assert_nothing_stored(store)


# -- a device account and a SIWC account side by side ------------------------------------------


async def test_prd268_the_loopback_login_never_reauthorizes_the_codex_client(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    from tests.integration.test_chatgpt_login_flow import Browser
    from tests.integration.test_chatgpt_login_flow import make_login as make_loopback_login

    store = ChatGPTStore(tmp_path)
    await device_sign_in(store, fake_siwc)  # the Codex account is now the active one
    result = await make_loopback_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    (authorize,) = fake_siwc.authorize_requests
    assert authorize["client_id"] == "dynamic_agent_client"  # a first sign-in, not Codex's id
    assert result.client_id == "oaiapp_fake1" and store.active_client_id() == "oaiapp_fake1"
    # A second loopback sign-in reuses that SIWC account, even with the device one active.
    store.set_active(CODEX)
    again = await make_loopback_login(store, fake_siwc, Browser()).run(
        new_account=False, background_consent=False
    )
    assert again.client_id == "oaiapp_fake1"
    assert fake_siwc.authorize_requests[-1]["client_id"] == "oaiapp_fake1"
    assert store.load(CODEX) is not None and store.load(CODEX).is_device_code  # type: ignore[union-attr]


# -- the refusal ----------------------------------------------------------------------------------


async def test_prd268_a_device_credential_hands_out_no_token_while_the_route_gate_is_closed(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await device_sign_in(store, fake_siwc)
    credentials = ChatGPTCredentials(
        store, CODEX, endpoints=oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    )
    with pytest.raises(ChatGPTInferenceNotWiredError) as raised:
        await credentials.access_token()
    assert "chatgpt_device_probe.py" in str(raised.value)
    assert record.access_token not in str(raised.value)
    assert fake_siwc.codex_refresh_grants == 0
    status = chatgpt_status(store)
    assert status.state is ChatGPTSignIn.INFERENCE_NOT_WIRED and not status.usable


async def test_prd268_the_model_list_is_never_requested_with_a_device_token(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    from agenthicc.runners.model_catalog import ModelCatalogError, list_chatgpt_models

    store_root = tmp_path / ".agenthicc" / "providers" / "chatgpt"
    await device_sign_in(ChatGPTStore(store_root), fake_siwc)
    import os

    previous = os.environ.get("HOME")
    os.environ["HOME"] = str(tmp_path)
    try:
        with pytest.raises(ModelCatalogError):
            await list_chatgpt_models(CODEX, url=f"{fake_siwc.api_base}/models")
    finally:
        if previous is None:
            os.environ.pop("HOME")
        else:
            os.environ["HOME"] = previous
    assert fake_siwc.models_bearers == [] and fake_siwc.response_bearers == []


# -- refresh (Codex's request) -------------------------------------------------------------------


def aged(store: ChatGPTStore, record: ChatGPTRecord) -> ChatGPTRecord:
    """*record* as if its access token had expired an hour ago."""
    import time

    old = replace(record, saved_at=time.time() - record.expires_in - 3600)
    store.save(old)
    return old


def credentials_for(store: ChatGPTStore, server: FakeSIWC) -> ChatGPTCredentials:
    async def no_sleep(_: float) -> None:
        await asyncio.sleep(0)  # a real sleep yields; lock polling needs the loop to run

    return ChatGPTCredentials(
        store,
        CODEX,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(server.issuer),
        sleep=no_sleep,
    )


async def test_prd268_a_device_refresh_sends_codexs_json_request_and_rotates_the_token(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    wired: None,
) -> None:
    store = ChatGPTStore(tmp_path)
    old = aged(store, await device_sign_in(store, fake_siwc))
    token = await credentials_for(store, fake_siwc).access_token()

    assert fake_siwc.codex_refresh_grants == 1 and fake_siwc.refresh_grants == 0
    assert fake_siwc.codex_refresh_content_types == ["application/json"]
    refresh = fake_siwc.codex_token_requests[-1]
    assert refresh == {
        "client_id": CODEX_CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": old.refresh_token,
    }
    saved = store.load(CODEX)
    assert saved is not None and saved.access_token == token != old.access_token
    assert saved.refresh_token not in ("", old.refresh_token)  # rotated and persisted
    assert saved.id_token and saved.plan_usage_enabled and saved.is_device_code
    assert saved.expires_in in range(3590, 3601) and saved.reauthentication_reason == ""
    # Plan usage is not derived from the SIWC scope for this client: still enabled.
    assert chatgpt_status(store).state is ChatGPTSignIn.SIGNED_IN


async def test_prd268_concurrent_device_refreshes_spend_the_refresh_token_once(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    wired: None,
) -> None:
    store = ChatGPTStore(tmp_path)
    aged(store, await device_sign_in(store, fake_siwc))
    tokens = await asyncio.gather(
        *(credentials_for(store, fake_siwc).access_token() for _ in range(4))
    )
    assert len(set(tokens)) == 1 and fake_siwc.codex_refresh_grants == 1


@pytest.mark.parametrize(
    "failure",
    [
        (401, {"error": {"code": "refresh_token_expired"}}),
        (401, {"error": {"code": "refresh_token_reused"}}),
        (400, {"error": "invalid_grant"}),
        (401, {}),  # Codex: any 401 is permanent
    ],
)
async def test_prd268_a_terminal_device_refresh_error_clears_the_tokens_and_names_the_device_login(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    wired: None,
    failure: tuple[int, dict[str, object]],
) -> None:
    store = ChatGPTStore(tmp_path)
    aged(store, await device_sign_in(store, fake_siwc))
    fake_siwc.codex_token_failures.append(failure)
    with pytest.raises(ChatGPTReauthenticationRequired) as raised:
        await credentials_for(store, fake_siwc).access_token()
    assert "agenthicc provider login chatgpt --device-code" in str(raised.value)
    cleared = store.load(CODEX)
    assert cleared is not None and not cleared.has_tokens and not cleared.access_token
    assert cleared.reauthentication_reason == raised.value.code != ""
    status = chatgpt_status(store)
    assert status.state is ChatGPTSignIn.REAUTHENTICATION_REQUIRED
    assert status.login_command == "agenthicc provider login chatgpt --device-code"


async def test_prd268_a_reused_device_refresh_token_is_terminal_against_the_server(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    wired: None,
) -> None:
    store = ChatGPTStore(tmp_path)
    old = aged(store, await device_sign_in(store, fake_siwc))
    await credentials_for(store, fake_siwc).access_token()  # spends and rotates it
    store.save(replace(old))  # a stale copy of the spent token comes back (a restored backup)
    with pytest.raises(ChatGPTReauthenticationRequired) as raised:
        await credentials_for(store, fake_siwc).access_token()
    assert raised.value.code == "refresh_token_reused"


async def test_prd268_a_server_error_keeps_the_device_credentials_and_retries(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    wired: None,
) -> None:
    store = ChatGPTStore(tmp_path)
    old = aged(store, await device_sign_in(store, fake_siwc))
    fake_siwc.codex_token_failures.extend([(503, {}), (503, {})])
    token = await credentials_for(store, fake_siwc).access_token()
    assert token != old.access_token and len(fake_siwc.codex_token_requests) == 4  # 1 + 3

    fake_siwc.codex_token_failures.extend([(500, {})] * 3)
    aged(store, store.load(CODEX))  # type: ignore[arg-type]
    with pytest.raises(ChatGPTRefreshError) as raised:
        await credentials_for(store, fake_siwc).access_token()
    assert raised.value.code == "http_500"
    kept = store.load(CODEX)
    assert kept is not None and kept.has_tokens


# -- logout, and the command ------------------------------------------------------------------------


async def test_prd268_logout_revokes_a_device_account_through_the_discovered_endpoint(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await device_sign_in(store, fake_siwc)
    result = await logout(
        store, CODEX, endpoints=oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    )
    assert result.cleared and result.revocation_confirmed
    (revoked,) = fake_siwc.revoke_requests
    assert revoked["token"] == record.refresh_token and revoked["client_id"] == CODEX_CLIENT_ID
    cleared = store.load(CODEX)
    assert cleared is not None and not cleared.has_tokens and not cleared.id_token


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


@pytest.fixture
def command(
    fake_siwc: FakeSIWC,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> FakeSIWC:
    monkeypatch.setattr(
        provider_commands,
        "_endpoints",
        lambda: oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer),
    )
    monkeypatch.setattr(provider_commands, "_models_url", lambda: f"{fake_siwc.api_base}/models")
    return fake_siwc


async def test_prd268_the_command_signs_in_reports_status_and_signs_out(
    home: Path,
    command: FakeSIWC,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await provider_commands.provider_login(
        CLIContext(), "chatgpt", device_code=True, allow_background=True
    )
    out = capsys.readouterr().out
    assert "ABCD-1234" in out and "/codex/device" in out and "unofficial" in out
    assert "Signed in to ChatGPT as person@example.com (device code)." in out
    assert "Background use: allowed." in out
    # No models are listed and no session is offered: the route is not wired.
    assert "Models on your plan" not in out and "/model" not in out
    assert "chatgpt_device_probe.py" in out
    assert command.models_bearers == []
    store = ChatGPTStore()
    record = store.load_active()
    assert record is not None and record.is_device_code
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in out

    provider_commands.provider_status(CLIContext(), "chatgpt")
    status = capsys.readouterr().out
    assert "ChatGPT plan: inference not wired" in status
    assert "Sign-in: device code (Codex's client registration; unofficial)" in status
    assert (
        "Fix: from an agenthicc checkout, run `uv run python scripts/chatgpt_device_probe.py`"
        in status
    )
    assert "Select it with /model" not in status
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in status

    await provider_commands.provider_logout(CLIContext(), "chatgpt")
    assert "signed out and revoked" in capsys.readouterr().out
    provider_commands.provider_status(CLIContext(), "chatgpt")
    after = capsys.readouterr().out
    assert "signed out" in after
    assert "Fix: run `agenthicc provider login chatgpt --device-code`" in after


@pytest.mark.parametrize("flag", ["no_browser", "new_account"])
async def test_prd268_device_code_cannot_be_combined_with_loopback_options(
    home: Path,
    command: FakeSIWC,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    with pytest.raises(SystemExit) as raised:
        await provider_commands.provider_login(
            CLIContext(), "chatgpt", device_code=True, **{flag: True}
        )
    assert raised.value.code == 1
    assert "--device-code cannot be combined" in capsys.readouterr().err
    assert command.device_usercode_requests == []


async def test_prd268_a_failed_device_login_prints_one_line_and_exits_nonzero(
    home: Path,
    command: FakeSIWC,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command.device_enabled = False
    with pytest.raises(SystemExit) as raised:
        await provider_commands.provider_login(
            CLIContext(), "chatgpt", device_code=True, allow_background=True
        )
    assert raised.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ") and "not enabled" in err and len(err.splitlines()) == 1
    assert_nothing_stored(ChatGPTStore())


async def test_prd268_a_closed_phase_0_gate_also_refuses_the_device_login(
    home: Path,
    command: FakeSIWC,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "PHASE_0_GATE_PASSED", False)
    with pytest.raises(SystemExit):
        await provider_commands.provider_login(CLIContext(), "chatgpt", device_code=True)
    assert command.device_usercode_requests == []


async def test_prd268_the_device_code_flag_is_wired_into_the_cli_parser() -> None:
    import argparse

    from agenthicc.cli.registry import _add_params

    parser = argparse.ArgumentParser()
    _add_params(parser, provider_commands.provider_login)
    parsed = parser.parse_args(["chatgpt", "--device-code"])
    assert parsed.device_code is True and parsed.provider == "chatgpt"
    assert parser.parse_args(["chatgpt"]).device_code is False
