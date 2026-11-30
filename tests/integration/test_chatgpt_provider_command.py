"""``agenthicc provider login|logout|status`` (PRD-268 section 6.1) against a fake server."""

from __future__ import annotations

import webbrowser
from pathlib import Path

import pytest

from agenthicc.cli.commands import provider as provider_commands
from agenthicc.cli.context import CLIContext
from agenthicc.providers.chatgpt import gate, oauth
from agenthicc.providers.chatgpt.store import ChatGPTStore
from tests.chatgpt_fake_server import FakeSIWC, fake_siwc  # noqa: F401
from tests.integration.test_chatgpt_login_flow import Browser

pytestmark = pytest.mark.integration


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


@pytest.fixture
def open_gate(
    fake_siwc: FakeSIWC,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Browser:
    """The gate open, the command pointed at the fake server and its browser at ours."""
    monkeypatch.setattr(gate, "PHASE_0_GATE_PASSED", True)
    monkeypatch.setattr(
        provider_commands,
        "_endpoints",
        lambda: oauth.ChatGPTEndpoints.for_issuer(fake_siwc.issuer),
    )
    monkeypatch.setattr(provider_commands, "_models_url", lambda: f"{fake_siwc.api_base}/models")
    browser = Browser()
    monkeypatch.setattr(webbrowser, "open", browser.open)
    return browser


async def test_prd268_the_phase_0_gate_is_passed_and_a_closed_gate_refuses_quietly(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert gate.PHASE_0_GATE_PASSED is True
    monkeypatch.setattr(gate, "PHASE_0_GATE_PASSED", False)
    with pytest.raises(SystemExit) as raised:
        await provider_commands.provider_login(CLIContext(), "chatgpt")
    assert raised.value.code == 1
    err = capsys.readouterr().err
    assert "switched off" in err and "Nothing was contacted" in err
    assert not (home / ".agenthicc").exists()


async def test_prd268_unknown_provider_is_refused(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for call in (
        provider_commands.provider_login(CLIContext(), "openai"),
        provider_commands.provider_logout(CLIContext(), "nope"),
    ):
        with pytest.raises(SystemExit):
            await call
    assert "Supported: chatgpt" in capsys.readouterr().err
    with pytest.raises(SystemExit) as raised:
        provider_commands.provider_status(CLIContext(), "nope")
    assert "chatgpt" in str(raised.value.code)


async def test_prd268_login_status_logout_round_trip(
    home: Path,
    open_gate: Browser,
    fake_siwc: FakeSIWC,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    provider_commands.provider_status(CLIContext(), "chatgpt")
    assert "signed out" in capsys.readouterr().out

    await provider_commands.provider_login(CLIContext(), "chatgpt", allow_background=True)
    out = capsys.readouterr().out
    assert "Signed in to ChatGPT as person@example.com." in out
    assert "You're using your ChatGPT plan." in out and "Background use: allowed." in out
    # It ends with the account's listed models and the one line that selects the provider.
    assert "Models on your plan:" in out and "gpt-6.1-sol  (GPT-6.1 Sol)" in out
    assert "gpt-6.1-hidden" not in out
    assert '[execution] provider = "chatgpt"' in out and "/model" in out
    store = ChatGPTStore()
    record = store.load_active()
    assert record is not None and record.background_consent
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in out

    provider_commands.provider_status(CLIContext(), "chatgpt")
    status = capsys.readouterr().out
    assert "ChatGPT plan: signed in" in status and "person@example.com" in status
    assert "Manage usage: https://chatgpt.com/settings/usage" in status
    assert "Fix:" not in status
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in status

    await provider_commands.provider_logout(CLIContext(), "chatgpt")
    assert "signed out and revoked" in capsys.readouterr().out
    cleared = store.load(record.client_id)
    assert cleared is not None and not cleared.has_tokens
    provider_commands.provider_status(CLIContext(), "chatgpt")
    after = capsys.readouterr().out
    assert "signed out" in after and "Fix: run `agenthicc provider login chatgpt`" in after


async def test_prd268_background_consent_defaults_to_no_without_a_terminal(
    home: Path,
    open_gate: Browser,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await provider_commands.provider_login(CLIContext(), "chatgpt")
    out = capsys.readouterr().out
    assert "Background use of your ChatGPT plan is off" in out
    record = ChatGPTStore().load_active()
    assert record is not None and record.background_consent is False


async def test_prd268_a_failed_login_prints_one_line_and_exits_nonzero(
    home: Path,
    open_gate: Browser,
    fake_siwc: FakeSIWC,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_siwc.callback_error = "access_denied"
    with pytest.raises(SystemExit) as raised:
        await provider_commands.provider_login(CLIContext(), "chatgpt", allow_background=True)
    assert raised.value.code == 1
    lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith("error:")]
    assert lines == ["error: Sign-in was cancelled in the browser."]
    assert ChatGPTStore().active_client_id() is None


async def test_prd268_plan_usage_not_granted_is_stated_plainly(
    home: Path,
    open_gate: Browser,
    fake_siwc: FakeSIWC,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_siwc.granted_scopes = tuple(s for s in oauth.SCOPES if s != oauth.PLAN_SCOPE)
    await provider_commands.provider_login(CLIContext(), "chatgpt")
    out = capsys.readouterr().out
    assert "plan usage was not granted" in out and "You're using your ChatGPT plan" not in out
    provider_commands.provider_status(CLIContext(), "chatgpt")
    assert "plan usage disabled" in capsys.readouterr().out


async def test_prd268_logout_all_and_an_unconfirmed_revocation(
    home: Path,
    open_gate: Browser,
    fake_siwc: FakeSIWC,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    await provider_commands.provider_login(CLIContext(), "chatgpt")
    await provider_commands.provider_login(CLIContext(), "chatgpt", new_account=True)
    capsys.readouterr()
    store = ChatGPTStore()
    assert len(store.client_ids()) == 2

    fake_siwc.revoke_failures.extend([503] * 3)
    await provider_commands.provider_logout(CLIContext(), "chatgpt", all_=True)
    out = capsys.readouterr().out
    assert "did not confirm the revocation" in out and "Settings > Security and login" in out
    assert "signed out and revoked" in out
    for client_id in store.client_ids():
        record = store.load(client_id)
        assert record is not None and not record.has_tokens


async def test_prd268_logout_when_not_signed_in(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    await provider_commands.provider_logout(CLIContext(), "chatgpt")
    assert "Not signed in to ChatGPT." in capsys.readouterr().out


async def test_prd268_login_says_plainly_when_the_model_list_cannot_be_read(
    home: Path,
    open_gate: Browser,
    fake_siwc: FakeSIWC,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_siwc.models_body = {"data": [{"id": "gpt-4o"}]}  # OpenAI's usual shape, not the plan's
    await provider_commands.provider_login(CLIContext(), "chatgpt")
    out = capsys.readouterr().out
    assert "Signed in to ChatGPT as" in out
    assert "Could not list your ChatGPT models" in out and "run /model later" in out
    assert "Models on your plan:" not in out
