"""Serialized refresh, rotation and logout of the ChatGPT credential (PRD-268 AC 4, 5, 13)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from agenthicc.providers.chatgpt import credentials as credentials_module
from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials, logout
from agenthicc.providers.chatgpt.errors import (
    ChatGPTAuthError,
    ChatGPTPersistError,
    ChatGPTReauthenticationRequired,
    ChatGPTRefreshError,
)
from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore
from tests.chatgpt_fake_server import FakeSIWC, fake_siwc  # noqa: F401
from tests.integration.test_chatgpt_login_flow import Browser, make_login

pytestmark = pytest.mark.integration

#: A fixed "now" so expiry is under the test's control.
NOW = 1_800_000_000.0


async def sign_in(store: ChatGPTStore, server: FakeSIWC) -> ChatGPTRecord:
    result = await make_login(store, server, Browser()).run(
        new_account=False, background_consent=True
    )
    record = store.load(result.client_id)
    assert record is not None
    return record


def age(store: ChatGPTStore, record: ChatGPTRecord, *, saved_at: float) -> ChatGPTRecord:
    """Rewrite *record* as if it had been saved at *saved_at*."""
    from dataclasses import replace

    aged = replace(record, saved_at=saved_at)
    store.save(aged)
    return aged


def make_credentials(
    store: ChatGPTStore,
    server: FakeSIWC,
    record: ChatGPTRecord,
    *,
    now: float = NOW,
    sleeps: list[float] | None = None,
) -> ChatGPTCredentials:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)
        await asyncio.sleep(0)  # a real sleep yields; lock polling needs the loop to run

    return ChatGPTCredentials(
        store,
        record.client_id,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(server.issuer),
        clock=lambda: now,
        sleep=sleep,
    )


async def test_prd268_a_valid_token_is_returned_without_a_request(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 600)
    token = await make_credentials(store, fake_siwc, record).access_token()
    assert token == record.access_token and fake_siwc.refresh_grants == 0


async def test_prd268_a_token_near_expiry_is_refreshed_and_every_field_rotates_together(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600 + 200)
    token = await make_credentials(store, fake_siwc, record).access_token()

    assert fake_siwc.refresh_grants == 1
    refresh = fake_siwc.token_requests[-1]
    assert refresh["grant_type"] == "refresh_token" and refresh["client_id"] == record.client_id
    assert refresh["refresh_token"] == record.refresh_token
    assert refresh["resource"] == "https://api.openai.com/v1" and "scope" not in refresh
    updated = store.load(record.client_id)
    assert updated is not None and updated.access_token == token != record.access_token
    assert updated.refresh_token != record.refresh_token and updated.id_token != ""
    assert updated.saved_at == NOW and updated.expires_in == 3600
    assert updated.email == record.email and updated.background_consent is True
    # Within the window now: the next call does not refresh again.
    assert await make_credentials(store, fake_siwc, updated).access_token() == token
    assert fake_siwc.refresh_grants == 1


async def test_prd268_earliest_refresh_at_defers_a_refresh_while_the_token_is_valid(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await sign_in(store, fake_siwc)
    from dataclasses import replace

    held = replace(record, saved_at=NOW - 3600 + 100, earliest_refresh_at=NOW + 1000)
    store.save(held)
    assert await make_credentials(store, fake_siwc, held).access_token() == held.access_token
    assert fake_siwc.refresh_grants == 0
    # Once the token has actually expired and a refresh is still not allowed: an error.
    expired = replace(held, saved_at=NOW - 7200)
    store.save(expired)
    with pytest.raises(ChatGPTRefreshError) as raised:
        await make_credentials(store, fake_siwc, expired).access_token()
    assert raised.value.code == "refresh_not_yet_allowed" and fake_siwc.refresh_grants == 0
    # After earliest_refresh_at the refresh happens.
    await make_credentials(store, fake_siwc, expired, now=NOW + 1001).access_token()
    assert fake_siwc.refresh_grants == 1


@pytest.mark.parametrize(
    "code",
    [
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    ],
)
async def test_prd268_each_terminal_refresh_code_clears_the_tokens_and_requires_sign_in(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    code: str,
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    fake_siwc.token_failures.append((400, {"error": code}))
    with pytest.raises(ChatGPTReauthenticationRequired) as raised:
        await make_credentials(store, fake_siwc, record).access_token()
    assert raised.value.code == code and "provider login chatgpt" in str(raised.value)
    cleared = store.load(record.client_id)
    assert cleared is not None and not cleared.has_tokens and cleared.access_token == ""
    assert cleared.reauthentication_reason == code
    # The registration and the retained ID token survive for the next sign-in.
    assert cleared.client_id == record.client_id and cleared.id_token == record.id_token
    # A later call does not send the cleared token again.
    before = len(fake_siwc.token_requests)
    with pytest.raises(ChatGPTReauthenticationRequired):
        await make_credentials(store, fake_siwc, cleared).access_token()
    assert len(fake_siwc.token_requests) == before


async def test_prd268_server_errors_retry_with_backoff_and_keep_the_credentials(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    fake_siwc.token_failures.extend([(503, {}), (429, {})])
    sleeps: list[float] = []
    token = await make_credentials(store, fake_siwc, record, sleeps=sleeps).access_token()
    assert sleeps == [0.5, 1.0] and token != record.access_token

    # Persistent 503: bounded attempts, then an error, credentials untouched.
    again = store.load(record.client_id)
    assert again is not None
    stale = age(store, again, saved_at=NOW - 3600)
    fake_siwc.token_failures.extend([(503, {})] * 5)
    before = len(fake_siwc.token_requests)
    with pytest.raises(ChatGPTRefreshError):
        await make_credentials(store, fake_siwc, stale).access_token()
    assert len(fake_siwc.token_requests) - before == credentials_module.MAX_ATTEMPTS
    assert store.load(record.client_id) == stale


async def test_prd268_invalid_client_is_a_generic_error_and_keeps_the_credentials(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    fake_siwc.token_failures.append((401, {"error": "invalid_client"}))
    with pytest.raises(ChatGPTAuthError) as raised:
        await make_credentials(store, fake_siwc, record).access_token()
    assert raised.value.code == "invalid_client"
    assert not isinstance(raised.value, ChatGPTReauthenticationRequired)
    assert store.load(record.client_id) == record


async def test_prd268_an_unrecognised_refusal_is_reported_without_clearing(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    fake_siwc.token_failures.append((400, {"error": "something_new"}))
    with pytest.raises(ChatGPTRefreshError) as raised:
        await make_credentials(store, fake_siwc, record).access_token()
    assert "something_new" in str(raised.value)
    assert store.load(record.client_id) == record


async def test_prd268_a_connection_failure_keeps_the_credentials(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    dead = oauth.ChatGPTEndpoints.for_issuer("http://127.0.0.1:9")
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await asyncio.sleep(0)

    credentials = ChatGPTCredentials(
        store, record.client_id, endpoints=dead, clock=lambda: NOW, sleep=sleep
    )
    with pytest.raises(ChatGPTRefreshError) as raised:
        await credentials.access_token()
    assert raised.value.code == "network" and len(sleeps) == credentials_module.MAX_ATTEMPTS - 1
    assert store.load(record.client_id) == record


async def test_prd268_signed_out_and_plan_disabled_records_are_not_used(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await sign_in(store, fake_siwc)
    nobody = ChatGPTCredentials(store, "oaiapp_unknown", clock=lambda: NOW)
    with pytest.raises(ChatGPTReauthenticationRequired) as signed_out:
        await nobody.access_token()
    assert signed_out.value.code == "signed_out"
    from dataclasses import replace

    store.save(replace(record, plan_usage_enabled=False))
    with pytest.raises(ChatGPTReauthenticationRequired) as disabled:
        await make_credentials(store, fake_siwc, record).access_token()
    assert disabled.value.code == "plan_usage_disabled"
    assert fake_siwc.refresh_grants == 0


async def test_prd268_concurrent_callers_in_one_process_refresh_once(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    fake_siwc.refresh_delay_s = 0.2
    credentials = [make_credentials(store, fake_siwc, record) for _ in range(4)]
    tokens = await asyncio.gather(*(item.access_token() for item in credentials))
    assert len(set(tokens)) == 1 and fake_siwc.refresh_grants == 1


_CHILD = """
import asyncio, sys, time
from pathlib import Path
from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials
from agenthicc.providers.chatgpt.store import ChatGPTStore

root, client_id, issuer, now = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])

async def main():
    credentials = ChatGPTCredentials(
        ChatGPTStore(Path(root)),
        client_id,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(issuer),
        clock=lambda: now,
    )
    print("TOKEN", await credentials.access_token())

asyncio.run(main())
"""


async def test_prd268_two_processes_refresh_once(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    fake_siwc.refresh_delay_s = 1.0  # long enough that the second process must wait
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).parents[2] / "src")
    environment.pop("COVERAGE_PROCESS_START", None)

    async def start() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _CHILD,
            str(tmp_path),
            record.client_id,
            fake_siwc.issuer,
            str(NOW),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )

    children = [await start(), await start()]
    outputs = await asyncio.wait_for(
        asyncio.gather(*(child.communicate() for child in children)), timeout=100
    )
    tokens: list[str] = []
    for child, (out, err) in zip(children, outputs, strict=True):
        assert child.returncode == 0, err.decode()
        tokens.append(out.decode().strip().split()[-1])

    assert fake_siwc.refresh_grants == 1  # the loser read the winner's record
    assert tokens[0] == tokens[1] and tokens[0] != record.access_token
    final = store.load(record.client_id)
    assert final is not None and final.access_token == tokens[0]
    assert final.refresh_token != record.refresh_token
    assert [
        r["refresh_token"] for r in fake_siwc.token_requests if r["grant_type"] == "refresh_token"
    ] == [record.refresh_token]


async def test_prd268_failed_persist_after_rotation_is_reported_and_the_old_token_is_not_reused(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)
    real_save = ChatGPTStore.save
    calls: list[str] = []

    def failing_once(self: ChatGPTStore, new: ChatGPTRecord) -> None:
        calls.append(new.access_token)
        if len(calls) == 1:
            raise ChatGPTPersistError("disk full")
        real_save(self, new)

    monkeypatch.setattr(ChatGPTStore, "save", failing_once)
    credentials = make_credentials(store, fake_siwc, record)
    with pytest.raises(ChatGPTPersistError) as raised:
        await credentials.access_token()
    assert "old one may be invalid" in str(raised.value)
    assert raised.value.code == "refresh_persist_failed"

    # The record on disk no longer offers the old refresh token...
    on_disk = store.load(record.client_id)
    assert on_disk is not None and not on_disk.has_tokens
    assert on_disk.reauthentication_reason == "refresh_persist_failed"
    # ... so neither this process nor a restart sends it to OpenAI again.
    grants = fake_siwc.refresh_grants
    with pytest.raises(ChatGPTReauthenticationRequired):
        await credentials.access_token()
    with pytest.raises(ChatGPTReauthenticationRequired):
        await make_credentials(store, fake_siwc, record).access_token()
    assert fake_siwc.refresh_grants == grants


async def test_prd268_when_even_the_tombstone_cannot_be_written_this_process_still_refuses(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ChatGPTStore(tmp_path)
    record = age(store, await sign_in(store, fake_siwc), saved_at=NOW - 3600)

    def always_failing(self: ChatGPTStore, new: ChatGPTRecord) -> None:
        raise ChatGPTPersistError("read-only file system")

    monkeypatch.setattr(ChatGPTStore, "save", always_failing)
    credentials = make_credentials(store, fake_siwc, record)
    with pytest.raises(ChatGPTPersistError):
        await credentials.access_token()
    grants = fake_siwc.refresh_grants
    with pytest.raises(ChatGPTReauthenticationRequired):
        await credentials.access_token()
    assert fake_siwc.refresh_grants == grants


# -- logout ----------------------------------------------------------------------


async def test_prd268_logout_revokes_and_keeps_client_id(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await sign_in(store, fake_siwc)
    host_id = store.host_id()
    result = await logout(
        store, record.client_id, endpoints=oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    )
    assert result.cleared and result.revocation_confirmed
    (request,) = fake_siwc.revoke_requests
    assert request == {
        "token": record.refresh_token,
        "token_type_hint": "refresh_token",
        "client_id": record.client_id,
    }
    cleared = store.load(record.client_id)
    assert cleared is not None
    assert (cleared.access_token, cleared.refresh_token, cleared.id_token) == ("", "", "")
    assert cleared.client_id == record.client_id and cleared.subject == record.subject
    assert cleared.reauthentication_reason == ""
    assert store.host_id() == host_id and store.active_client_id() == record.client_id
    # A revoked refresh token is useless to OpenAI afterwards.
    assert record.refresh_token in fake_siwc._dead_refresh_tokens


async def test_prd268_logout_retries_then_reports_an_unconfirmed_revocation_and_still_clears(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await sign_in(store, fake_siwc)
    fake_siwc.revoke_failures.extend([503, 503, 503])
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        await asyncio.sleep(0)

    result = await logout(
        store,
        record.client_id,
        endpoints=oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer),
        sleep=sleep,
    )
    assert result.cleared and not result.revocation_confirmed
    assert len(fake_siwc.revoke_requests) == credentials_module.MAX_ATTEMPTS
    assert sleeps == [0.5, 1.0]
    cleared = store.load(record.client_id)
    assert cleared is not None and not cleared.has_tokens and cleared.client_id == record.client_id


async def test_prd268_logout_of_a_definite_refusal_is_not_retried(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await sign_in(store, fake_siwc)
    fake_siwc.revoke_failures.append(400)
    result = await logout(
        store, record.client_id, endpoints=oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    )
    assert not result.revocation_confirmed and len(fake_siwc.revoke_requests) == 1


async def test_prd268_logout_with_nothing_signed_in_does_nothing(
    tmp_path: Path,
    fake_siwc: FakeSIWC,  # noqa: F811
) -> None:
    store = ChatGPTStore(tmp_path)
    record = await sign_in(store, fake_siwc)
    endpoints = oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer)
    await logout(store, record.client_id, endpoints=endpoints)
    again = await logout(store, record.client_id, endpoints=endpoints)
    assert not again.cleared and len(fake_siwc.revoke_requests) == 1
    missing = await logout(store, "oaiapp_nobody", endpoints=endpoints)
    assert not missing.cleared


def test_prd268_the_record_file_never_holds_a_scope_or_token_in_the_lock_file(
    tmp_path: Path,
) -> None:
    store = ChatGPTStore(tmp_path)
    store.host_id()
    with store.lock("oaiapp_one"):
        pass
    assert store.lock_path("oaiapp_one").read_bytes() in (b"\0", b"")
    assert json.loads(store.host_path.read_text("utf-8"))["ext_agent_host_id"].startswith(
        "urn:uuid:"
    )
