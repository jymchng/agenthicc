"""PRD-268 FR-6: ``chatgpt`` is a credential state of its own and is never keyless."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agenthicc.config import AgenthiccConfig, ExecutionSettings
from agenthicc.providers.chatgpt.state import (
    ChatGPTSignIn,
    background_consent_granted,
    chatgpt_status,
    store_for_home,
)
from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore
from agenthicc.runners.preflight import CredentialKind, check_credentials, credential_state

pytestmark = pytest.mark.unit


def _record(*, plan_usage_enabled: bool = True, background_consent: bool = False) -> ChatGPTRecord:
    return ChatGPTRecord(
        email="person@example.com",
        issuer="https://auth.openai.com",
        subject="u",
        client_id="oaiapp_abcdef",
        ext_agent_host_id="urn:uuid:11111111-1111-4111-8111-111111111111",
        id_token="i",
        access_token="a",
        refresh_token="r",
        token_type="Bearer",
        expires_in=3600,
        scopes=("openid",),
        saved_at=1.0,
        plan_usage_enabled=plan_usage_enabled,
        background_consent=background_consent,
    )


def _sign_in(home: Path, record: ChatGPTRecord) -> ChatGPTStore:
    store = store_for_home(home)
    store.save(record)
    store.set_active(record.client_id)
    return store


def test_prd268_chatgpt_is_never_keyless(tmp_path: Path) -> None:
    config = AgenthiccConfig()
    state = credential_state(config, "chatgpt", "", {}, home=tmp_path)
    assert state.kind is CredentialKind.MISSING and not state.usable
    assert "agenthicc provider login chatgpt" in state.fix
    # An API key in the environment does not make a plan sign-in usable.
    keyed = credential_state(config, "chatgpt", "", {"OPENAI_API_KEY": "sk-x"}, home=tmp_path)
    assert keyed.kind is CredentialKind.MISSING
    # ollama is keyless on purpose; an unknown provider needs nothing, as before.
    assert credential_state(config, "ollama", "", {}, home=tmp_path).kind is CredentialKind.KEYLESS
    assert credential_state(config, "nope", "", {}, home=tmp_path).kind is CredentialKind.KEYLESS


def test_prd268_the_four_sign_in_states(tmp_path: Path) -> None:
    assert chatgpt_status(store_for_home(tmp_path)).state is ChatGPTSignIn.SIGNED_OUT

    _sign_in(tmp_path, _record())
    status = chatgpt_status(store_for_home(tmp_path))
    assert status.state is ChatGPTSignIn.SIGNED_IN and status.usable
    assert status.account_label == "person@example.com"
    state = credential_state(AgenthiccConfig(), "chatgpt", "", {}, home=tmp_path)
    assert state.kind is CredentialKind.CHATGPT_PLAN and state.usable
    assert "person@example.com" in state.source

    _sign_in(tmp_path, _record(plan_usage_enabled=False))
    assert chatgpt_status(store_for_home(tmp_path)).state is ChatGPTSignIn.PLAN_USAGE_DISABLED
    disabled = credential_state(AgenthiccConfig(), "chatgpt", "", {}, home=tmp_path)
    assert not disabled.usable and "plan usage" in disabled.detail.lower()

    expired = _record().cleared(keep_id_token=True, reason="refresh_token_expired")
    _sign_in(tmp_path, expired)
    assert chatgpt_status(store_for_home(tmp_path)).state is ChatGPTSignIn.REAUTHENTICATION_REQUIRED
    assert not credential_state(AgenthiccConfig(), "chatgpt", "", {}, home=tmp_path).usable

    _sign_in(tmp_path, _record().cleared(keep_id_token=False))  # logged out
    assert chatgpt_status(store_for_home(tmp_path)).state is ChatGPTSignIn.SIGNED_OUT


def test_prd268_an_unreadable_record_is_not_read_as_signed_out(tmp_path: Path) -> None:
    store = _sign_in(tmp_path, _record())
    store.record_path("oaiapp_abcdef").write_text("{broken", encoding="utf-8")
    status = chatgpt_status(store)
    assert status.state is ChatGPTSignIn.REAUTHENTICATION_REQUIRED and status.reason == "unreadable"


def test_prd268_background_consent_defaults_to_no_and_needs_a_live_sign_in(tmp_path: Path) -> None:
    assert not background_consent_granted(store_for_home(tmp_path))
    store = _sign_in(tmp_path, _record(background_consent=False))
    assert not background_consent_granted(store)
    store = _sign_in(tmp_path, _record(background_consent=True))
    assert background_consent_granted(store)
    store = _sign_in(tmp_path, _record(background_consent=True).cleared(keep_id_token=False))
    assert not background_consent_granted(store)


def test_prd268_preflight_blocks_a_chatgpt_session_with_no_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config = AgenthiccConfig()
    config.execution = replace(ExecutionSettings(), provider="chatgpt")
    issue = check_credentials(config, {})
    assert issue is not None and issue.blocking
    assert "agenthicc provider login chatgpt" in issue.text
    assert "No API key" not in issue.text

    _sign_in(tmp_path, _record())
    assert check_credentials(config, {}) is None


def test_prd268_reading_the_state_does_not_import_the_extra_or_the_transport(
    tmp_path: Path,
) -> None:
    import subprocess

    code = (
        "import sys; from pathlib import Path\n"
        "from agenthicc.providers.chatgpt.state import chatgpt_status, store_for_home\n"
        f"chatgpt_status(store_for_home(Path({str(tmp_path)!r})))\n"
        "assert 'jwt' not in sys.modules and 'aiohttp' not in sys.modules\n"
        "assert 'httpx' not in sys.modules\n"
    )
    environment = {"PYTHONPATH": str(Path(__file__).parents[2] / "src"), "PATH": "/usr/bin"}
    result = subprocess.run(
        [sys.executable, "-c", code], env=environment, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
