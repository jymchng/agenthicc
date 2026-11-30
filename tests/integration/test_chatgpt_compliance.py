"""PRD-268 section 6.8: the terms' obligations are enforced in code (acceptance 10, 11, 12).

Background use needs the consent recorded at sign-in; a ChatGPT-plan session is never served
beyond this machine; a token never reaches an exported or displayed artifact.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthicc.background.model import LaunchSpec
from agenthicc.background.supervisor import BackgroundSupervisor, LaunchPreflightError
from agenthicc.cli.commands import schedules as schedule_commands
from agenthicc.cli.commands import session_service as serve_commands
from agenthicc.cli.context import CLIContext
from agenthicc.config import AgenthiccConfig, _redact_value, load_config
from agenthicc.runners import headless
from agenthicc.runners.preflight import (
    CredentialKind,
    background_use_refusal,
    check_session,
    credential_state,
)
from agenthicc.runners.tui_session import TUISession
from agenthicc.tui.runtime.session_export import _Redactor
from tests.chatgpt_fake_server import fake_siwc  # noqa: F401
from tests.chatgpt_session import SignedIn, signed_in, sign_in  # noqa: F401

pytestmark = pytest.mark.integration

PLAN = ("execution.provider=chatgpt", "execution.model=gpt-6.1-sol")
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyLTEyMyJ9.c2lnbmF0dXJlLXNpZ25hdHVyZQ"


def _config(*overrides: str, cwd: Path) -> AgenthiccConfig:
    return load_config(cli_overrides=list(overrides or PLAN), project_path=cwd / "none.toml")


async def _consenting(server: object, home: Path, mp: pytest.MonkeyPatch) -> SignedIn:
    return await sign_in(server, home, mp, background=True)  # type: ignore[arg-type]


# -- background use (D-7, D-11) -------------------------------------------------------------


async def test_prd268_background_without_consent_is_refused(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    launch = LaunchSpec(set_overrides=PLAN)
    for action in ("Start", "Resume", "Retry"):
        with pytest.raises(LaunchPreflightError) as raised:
            BackgroundSupervisor._require_chatgpt_use(launch, action=action, cwd=str(tmp_path))
        message = str(raised.value)
        assert message.startswith(f"{action} refused.")
        assert "agenthicc provider login chatgpt --allow-background" in message
    # Another provider is never refused on this account's behalf.
    assert background_use_refusal(AgenthiccConfig()) == ""


async def test_prd268_background_with_consent_runs(
    fake_siwc,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _consenting(fake_siwc, tmp_path, monkeypatch)
    BackgroundSupervisor._require_chatgpt_use(
        LaunchSpec(set_overrides=PLAN), action="Start", cwd=str(tmp_path)
    )
    assert background_use_refusal(_config(cwd=tmp_path)) == ""


async def test_prd268_a_detached_launch_with_an_unsupported_effort_is_refused(
    fake_siwc,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _consenting(fake_siwc, tmp_path, monkeypatch)
    for effort in ("none", "minimal"):
        with pytest.raises(LaunchPreflightError, match="do not support reasoning effort"):
            BackgroundSupervisor._require_chatgpt_use(
                LaunchSpec(set_overrides=PLAN, effort=effort), action="Resume", cwd=str(tmp_path)
            )
    BackgroundSupervisor._require_chatgpt_use(
        LaunchSpec(set_overrides=PLAN, effort="high"), action="Resume", cwd=str(tmp_path)
    )


async def test_prd268_a_schedule_on_a_chatgpt_profile_needs_the_consent(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    (repository / ".agenthicc").mkdir(parents=True)
    (repository / ".agenthicc" / "agenthicc.toml").write_text(
        '[providers.work]\nprovider = "chatgpt"\nmodel = "gpt-6.1-sol"\n'
        '[providers.plain]\nprovider = "ollama"\nmodel = "llama3.2"\n'
    )
    with pytest.raises(ValueError, match="--allow-background"):
        schedule_commands._validate_workflow_and_profile(
            CLIContext(), repository, "code_plan", "work"
        )
    # The check follows the profile's provider, not the account's mere existence.
    schedule_commands._validate_workflow_and_profile(CLIContext(), repository, "code_plan", "plain")


def _session_with(cfg: AgenthiccConfig) -> SimpleNamespace:
    return SimpleNamespace(_ctx=SimpleNamespace(cfg=cfg, cmd_registry={}))


async def test_prd268_a_loop_needs_the_consent_when_created_and_when_dispatched(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    session = _session_with(_config(cwd=tmp_path))
    refused = TUISession._validate_loop_payload(session, "check the build", None)  # type: ignore[arg-type]
    assert refused is not None and "--allow-background" in refused
    other = _session_with(AgenthiccConfig())
    assert TUISession._validate_loop_payload(other, "check the build", None) is None  # type: ignore[arg-type]


async def test_prd268_a_consented_loop_is_accepted(
    fake_siwc,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _consenting(fake_siwc, tmp_path, monkeypatch)
    session = _session_with(_config(cwd=tmp_path))
    assert TUISession._validate_loop_payload(session, "check the build", None) is None  # type: ignore[arg-type]


async def test_prd268_headless_counts_as_background(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    context = CLIContext(config=_config(cwd=tmp_path), headless=True)
    assert "--allow-background" in headless._chatgpt_background_refusal(context)
    with pytest.raises(SystemExit) as raised:
        await headless._run_headless(context)
    assert raised.value.code == 1
    payload = json.loads(capsys.readouterr().out.splitlines()[0])
    assert payload["status"] == "error" and payload["code"] == "background_consent"


async def test_prd268_headless_on_another_provider_is_not_asked(tmp_path: Path) -> None:
    assert headless._chatgpt_background_refusal(CLIContext(config=AgenthiccConfig())) == ""


# -- local runtime only (section 6.8) -------------------------------------------------------


async def test_prd268_serve_non_loopback_refused(tmp_path: Path) -> None:
    plan = CLIContext(config=_config(cwd=tmp_path))
    for host in ("0.0.0.0", "192.168.1.5", "example.com"):
        with pytest.raises(SystemExit, match="loopback"):
            await serve_commands.session_serve(plan, host=host, auth_token="t")
    # Loopback and other providers are not this guard's business.
    serve_commands._refuse_remote_chatgpt_serve(plan, "127.0.0.1")
    serve_commands._refuse_remote_chatgpt_serve(plan, "::1")
    serve_commands._refuse_remote_chatgpt_serve(CLIContext(config=AgenthiccConfig()), "0.0.0.0")


# -- no secret in an artifact (FR-12) -------------------------------------------------------


def test_prd268_tokens_never_reach_any_artifact() -> None:
    options = {"extra_query": {"note": f"Bearer {JWT}", "ok": "fine"}, "other": JWT}
    redacted = json.dumps(_redact_value(options))
    assert JWT not in redacted and "fine" in redacted

    cleaned = _Redactor()
    exported = json.dumps(
        cleaned.value(
            {
                "messages": [{"text": f"my token is {JWT} ok"}],
                "headers": {"Authorization": f"Bearer {JWT}"},
                "refresh_token": "opaque-196-char-value",
            }
        )
    )
    assert JWT not in exported and "opaque-196-char-value" not in exported
    assert cleaned.count >= 3


async def test_prd268_the_record_is_not_in_a_status_or_a_failure_message(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agenthicc.cli.commands import provider as provider_commands

    record = signed_in.store.load(signed_in.client_id)
    assert record is not None
    provider_commands.provider_status(CLIContext(), "chatgpt")
    state = credential_state(_config(cwd=tmp_path), "chatgpt", "", {})
    shown = capsys.readouterr().out + repr(state) + str(state)
    for secret in (record.access_token, record.refresh_token, record.id_token):
        assert secret not in shown
    assert state.kind is CredentialKind.CHATGPT_PLAN


# -- pre-flight (model, effort, sampling) ---------------------------------------------------


async def test_prd268_preflight_blocks_a_missing_model_and_an_unsupported_effort(
    signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    env: dict[str, str] = {}
    base = _config("execution.provider=chatgpt", cwd=tmp_path)
    issues = {issue.message: issue for issue in check_session(base, env, cwd=tmp_path)}
    missing = issues["No model is configured for chatgpt."]
    assert missing.blocking and "/model" in missing.fix

    effort = dataclasses.replace(_config(cwd=tmp_path).execution, effort="minimal")
    config = _config(cwd=tmp_path)
    config.execution = effort
    found = [i for i in check_session(config, env, cwd=tmp_path) if "reasoning effort" in i.message]
    assert (
        len(found) == 1
        and found[0].blocking
        and "low, medium, high, xhigh, max" in found[0].message
    )

    sampled = _config(*PLAN, "execution.top_p=0.5", cwd=tmp_path)
    notes = [i for i in check_session(sampled, env, cwd=tmp_path) if "top_p" in i.message]
    assert len(notes) == 1 and not notes[0].blocking and notes[0].severity == "info"

    clean = [i for i in check_session(_config(cwd=tmp_path), env, cwd=tmp_path) if i.blocking]
    assert clean == []
