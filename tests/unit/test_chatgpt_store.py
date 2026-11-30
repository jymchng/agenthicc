"""The ChatGPT plan credential store (PRD-268 FR-2, section 6.3)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from agenthicc.providers.chatgpt.errors import ChatGPTStoreError
from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore, valid_client_id

pytestmark = pytest.mark.unit

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="0600/0700 are Unix-only")


def _record(
    client_id: str = "oaiapp_one",
    *,
    access_token: str = "at-secret",
    earliest_refresh_at: float | None = None,
) -> ChatGPTRecord:
    return ChatGPTRecord(
        email="person@example.com",
        issuer="https://auth.openai.com",
        subject="user-1",
        client_id=client_id,
        ext_agent_host_id="urn:uuid:11111111-1111-4111-8111-111111111111",
        id_token="idt-secret",
        access_token=access_token,
        refresh_token="rt-secret",
        token_type="Bearer",
        expires_in=3600,
        scopes=("openid", "offline_access"),
        saved_at=1000.0,
        earliest_refresh_at=earliest_refresh_at,
    )


def test_prd268_record_is_owner_only_atomic_and_per_client(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path / "chatgpt")
    first, second = _record("oaiapp_one"), _record("oaiapp_two", access_token="at-two")
    store.save(first)
    store.save(second)

    assert store.load("oaiapp_one") == first
    assert store.load("oaiapp_two") == second
    assert store.load("oaiapp_none") is None
    assert store.client_ids() == ("oaiapp_one", "oaiapp_two")
    if sys.platform != "win32":
        for client in ("oaiapp_one", "oaiapp_two"):
            assert stat.S_IMODE(store.record_path(client).stat().st_mode) == 0o600
        assert stat.S_IMODE(store.root.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.accounts_dir.stat().st_mode) == 0o700

    # Replacing a record leaves no temporary file behind.
    store.save(_record("oaiapp_one", access_token="at-new"))
    assert sorted(path.name for path in store.accounts_dir.iterdir()) == [
        "oaiapp_one.json",
        "oaiapp_two.json",
    ]
    loaded = store.load("oaiapp_one")
    assert loaded is not None and loaded.access_token == "at-new"


def test_prd268_record_repr_never_contains_a_token() -> None:
    text = repr(_record())
    for secret in ("idt-secret", "at-secret", "rt-secret"):
        assert secret not in text


def test_prd268_a_leftover_temporary_file_is_ignored(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    store.save(_record())
    (store.accounts_dir / ".oaiapp_one-abc.tmp").write_text("{torn", encoding="utf-8")
    assert store.load("oaiapp_one") == _record()
    assert store.client_ids() == ("oaiapp_one",)


def test_prd268_a_corrupt_record_fails_closed(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    store.save(_record())
    store.record_path("oaiapp_one").write_text("{not json", encoding="utf-8")
    with pytest.raises(ChatGPTStoreError):
        store.load("oaiapp_one")
    store.record_path("oaiapp_one").write_text(json.dumps({"client_id": "oaiapp_one"}), "utf-8")
    with pytest.raises(ChatGPTStoreError):
        store.load("oaiapp_one")


def test_prd268_a_record_for_another_client_id_is_refused(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    store.save(_record("oaiapp_one"))
    store.record_path("oaiapp_two").write_bytes(store.record_path("oaiapp_one").read_bytes())
    with pytest.raises(ChatGPTStoreError):
        store.load("oaiapp_two")


@pytest.mark.parametrize(
    "client_id", ["", "../x", "a/b", "a\\b", ".hidden", "a..b", "x" * 200, "a b"]
)
def test_prd268_client_id_is_validated_before_a_path_is_built(
    tmp_path: Path, client_id: str
) -> None:
    assert not valid_client_id(client_id)
    store = ChatGPTStore(tmp_path)
    with pytest.raises(ChatGPTStoreError):
        store.record_path(client_id)
    with pytest.raises(ChatGPTStoreError):
        store.set_active(client_id)


def test_prd268_host_id_is_created_once_and_persists(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    first = store.host_id()
    assert first.startswith("urn:uuid:")
    assert ChatGPTStore(tmp_path).host_id() == first
    assert json.loads(store.host_path.read_text("utf-8")) == {"ext_agent_host_id": first}
    if sys.platform != "win32":
        assert stat.S_IMODE(store.host_path.stat().st_mode) == 0o600


def test_prd268_a_malformed_host_id_is_an_error_not_a_new_id(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    store.host_id()
    store.host_path.write_text(json.dumps({"ext_agent_host_id": "not-a-urn"}), "utf-8")
    with pytest.raises(ChatGPTStoreError):
        store.host_id()


def test_prd268_active_account_round_trips(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    assert store.active_client_id() is None and store.load_active() is None
    store.save(_record("oaiapp_one"))
    store.set_active("oaiapp_one")
    assert store.active_client_id() == "oaiapp_one"
    assert store.load_active() == _record("oaiapp_one")


def test_prd268_cleared_record_keeps_registration_and_identity() -> None:
    record = _record(earliest_refresh_at=5.0)
    kept = record.cleared(keep_id_token=True, reason="invalid_grant")
    assert (kept.access_token, kept.refresh_token) == ("", "")
    assert kept.id_token == "idt-secret" and kept.reauthentication_reason == "invalid_grant"
    assert not kept.has_tokens and kept.earliest_refresh_at is None
    gone = record.cleared(keep_id_token=False)
    assert gone.id_token == ""
    for cleared in (kept, gone):
        assert cleared.client_id == record.client_id
        assert cleared.ext_agent_host_id == record.ext_agent_host_id
        assert cleared.subject == record.subject


def test_prd268_lock_path_sits_beside_the_record(tmp_path: Path) -> None:
    store = ChatGPTStore(tmp_path)
    assert store.lock_path("oaiapp_one") == store.accounts_dir / "oaiapp_one.lock"
    assert os.path.dirname(store.record_path("oaiapp_one")) == str(store.accounts_dir)
