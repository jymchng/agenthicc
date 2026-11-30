"""PRD-268 FR-9, FR-11, FR-14, FR-15: effort, the status line, ``/status``, the docs and the floor."""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console
from rich.text import Text

from agenthicc.commands.builtins import _cmd_effort, _preflight_rows
from agenthicc.commands.command import CommandContext
from agenthicc.config import AgenthiccConfig
from agenthicc.effort import EffortState
from agenthicc.providers.chatgpt.state import store_for_home
from agenthicc.providers.chatgpt.store import ChatGPTRecord
from agenthicc.runners.model_switch import ModelChoice
from agenthicc.runners.tui_session import TUISession
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.workspace.components import StatusLine, status_sentence

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def _cfg(provider: str = "chatgpt") -> AgenthiccConfig:
    config = AgenthiccConfig()
    config.execution.provider = provider
    config.execution.model = "gpt-6.1-sol"
    return config


class _Effort:
    """``/effort`` on a live config, with the TUI's ``set_effort`` behind it."""

    def __init__(self, provider: str = "chatgpt") -> None:
        self.cfg = _cfg(provider)
        self.state = EffortState()
        self.console = Console(record=True, width=120)
        self.notes: list[tuple[str, str]] = []
        session = SimpleNamespace(
            _ctx=SimpleNamespace(effort=self.state, cfg=self.cfg, app_state=AppState())
        )
        self._set = lambda value: TUISession.set_effort(session, value)  # type: ignore[arg-type]

    def run(self, args: str) -> str:
        ctx = CommandContext(
            text=f"/effort {args}",
            args=args,
            model="m",
            console=self.console,
            config=self.cfg,
            effort=self.state,
            set_effort=self._set,
            transient_notify=lambda severity, text: self.notes.append((severity, text)),
        )
        assert _cmd_effort(ctx) is True
        return "\n".join([self.console.export_text(clear=True), *(t for _, t in self.notes)])


@pytest.mark.parametrize("level", ["none", "minimal"])
def test_prd268_effort_none_and_minimal_are_refused_not_coerced(level: str) -> None:
    harness = _Effort()
    harness.run("high")
    out = harness.run(level)
    assert f"do not support reasoning effort {level}" in out
    assert "low, medium, high, xhigh, max" in out
    # The value in force is unchanged, and nothing was sent to another rung.
    assert harness.state.session == "high" and harness.cfg.execution.effort == "high"


@pytest.mark.parametrize("level", ["low", "medium", "high", "xhigh", "max", "custom:ultra"])
def test_prd268_supported_efforts_apply(level: str) -> None:
    harness = _Effort()
    harness.run(level)
    assert harness.state.session == level


def test_prd268_other_providers_still_take_the_whole_ladder() -> None:
    harness = _Effort("openai")
    harness.run("minimal")
    assert harness.state.session == "minimal"


def test_prd268_the_effort_report_marks_the_two_unsupported_rungs() -> None:
    report = _Effort().run("")
    lines = {line.strip(" *").split()[0]: line for line in report.splitlines() if line.strip(" *")}
    assert "not supported by ChatGPT plan models" in lines["none"]
    assert "not supported by ChatGPT plan models" in lines["minimal"]
    assert "not supported" not in lines["high"]
    assert "not supported" not in _Effort("openai").run("")


def test_prd268_a_model_switch_to_chatgpt_is_refused_while_an_unsupported_effort_is_set() -> None:
    cfg = _cfg("openai")
    cfg.execution.effort = "none"
    session = SimpleNamespace(_ctx=SimpleNamespace(cfg=cfg))
    choice = ModelChoice(provider="chatgpt", model="gpt-6.1-sol")
    message = TUISession._apply_model(session, choice)  # type: ignore[arg-type]
    assert message.startswith("Cannot use chatgpt/gpt-6.1-sol:") and "effort none" in message
    assert cfg.execution.provider == "openai"


def test_prd268_the_status_line_says_using_chatgpt_plan_beside_the_model() -> None:
    state = AppState()
    state.conversation.model_name.set("chatgpt/gpt-6.1-sol")
    quiet = Text.from_markup(StatusLine(state).markup(160)).plain
    assert "ChatGPT plan" not in quiet
    state.conversation.plan_usage.set(True)
    line = Text.from_markup(StatusLine(state).markup(160)).plain
    assert "Using ChatGPT plan" in line and line.index("gpt-6.1-sol") < line.index("Using ChatGPT")
    assert "Using ChatGPT plan" in status_sentence(state)
    state.conversation.plan_usage.set(False)
    assert "ChatGPT plan" not in Text.from_markup(StatusLine(state).markup(160)).plain


def test_prd268_status_shows_the_account_and_the_usage_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    store = store_for_home(None)
    record = ChatGPTRecord(
        email="person@example.com",
        issuer="https://auth.openai.com",
        subject="u",
        client_id="oaiapp_abcdef123456",
        ext_agent_host_id="urn:uuid:11111111-1111-4111-8111-111111111111",
        id_token="i",
        access_token="SECRET-ACCESS",
        refresh_token="SECRET-REFRESH",
        token_type="Bearer",
        expires_in=3600,
        scopes=("openid",),
        saved_at=1.0,
        background_consent=True,
    )
    store.save(record)
    store.set_active(record.client_id)
    ctx = SimpleNamespace(config=_cfg(), app_state=None)
    rows = dict(_preflight_rows(ctx))  # type: ignore[arg-type]
    assert rows["Credential"].startswith("chatgpt: ChatGPT plan sign-in")
    assert "person@example.com" in rows["ChatGPT account"]
    assert "background use allowed" in rows["ChatGPT account"]
    assert rows["Manage usage"] == "https://chatgpt.com/settings/usage"
    assert "SECRET" not in repr(rows)


# -- documentation and the floor ------------------------------------------------------------


def test_prd268_floor_matches_the_release_with_the_transport() -> None:
    dependencies = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    (declared,) = [item for item in dependencies if item.startswith("lauren-ai")]
    assert declared.replace(" ", "") == "lauren-ai[anthropic,openai,ollama,litellm]>=1.8.1,<2"
    # agenthicc carries no private copy of the transport and pins no openai SDK of its own.
    assert not [item for item in dependencies if item.replace(" ", "").startswith("openai")]
    from lauren_ai import OpenAIResponsesTransport, ResponsesOptions

    assert OpenAIResponsesTransport and ResponsesOptions
    assert not list((ROOT / "src" / "agenthicc").rglob("*responses_transport*"))


def test_prd268_docs_mention_terms_and_commands() -> None:
    guide = (ROOT / "docs" / "guides" / "chatgpt-plan.md").read_text()
    for needle in (
        "agenthicc provider login chatgpt",
        "--allow-background",
        "https://chatgpt.com/settings/usage",
        "preview",
        "suspend",
        "never switches",
        "loopback",
    ):
        assert needle in guide, needle
    assert "not a selectable" not in guide and "until the gate" not in guide
    configuration = (ROOT / "docs" / "guides" / "configuration.md").read_text()
    assert "provider login chatgpt" in configuration
    cli = (ROOT / "docs" / "reference" / "cli.md").read_text()
    assert "provider login chatgpt" in cli and "not a selectable" not in cli
    llms = (ROOT / "llms-full.txt").read_text()
    assert "providers.chatgpt.policy" in llms or "ChatGPTPlanError" in llms
    assert "PHASE_0_GATE_PASSED` is set" not in llms
