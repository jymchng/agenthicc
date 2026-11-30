"""PRD-266: the ``/model`` grammar, its completions, and what accepting one does.

The endpoints are ``httpx.MockTransport`` fakes and every cache lives under
``tmp_path``. The handler is driven through a real :class:`CommandContext`, the
completions through the real trigger, and acceptance through the real composer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from pathlib import Path

import httpx
import pytest
from rich.console import Console

from agenthicc.commands.builtins import (
    _MODEL_SUBCOMMANDS,
    _cmd_model,
    _model_busy_policy,
    build_builtin_registry,
)
from agenthicc.commands.command import BusyPolicy, CommandContext, CompletionContext
from agenthicc.config import AgenthiccConfig, ProviderProfile
from agenthicc.runners.model_catalog import ModelCatalog, ModelCatalogCache
from agenthicc.runners.model_switch import ModelChoice
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.input.unified_session import UnifiedInputSession
from agenthicc.tui.runtime.commands import CommandBus, SendMessageCommand
from agenthicc.tui.trigger import TriggerManager
from agenthicc.tui.triggers.slash_command import SlashCommandTrigger, _requires_argument
from agenthicc.tui.workspace.overlay import OverlayHost
from agenthicc.tui.workspace.overlays.choice_picker import ChoicePickerOverlay
from tests.unit.test_model_catalog import ALPHA_KEY, BETA_KEY, NOW, SECRETS, Wire

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALPHA_KEY", ALPHA_KEY)
    monkeypatch.setenv("BETA_KEY", BETA_KEY)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-not-a-real-key")


def _cfg() -> AgenthiccConfig:
    cfg = AgenthiccConfig()
    cfg.execution.provider = "anthropic"
    cfg.execution.model = "claude-test"
    cfg.providers["alpha"] = ProviderProfile(
        name="alpha",
        provider="openai",
        base_url="https://alpha.example/v1",
        api_key_env="ALPHA_KEY",
    )
    cfg.providers["beta"] = ProviderProfile(
        name="beta", provider="openai", base_url="https://beta.example/v1", api_key_env="BETA_KEY"
    )
    return cfg


class Harness:
    """A ``/model`` command context with a recording switch, picker and task queue."""

    def __init__(
        self,
        tmp_path: Path,
        wire: Wire | None = None,
        cfg: AgenthiccConfig | None = None,
        *,
        interactive: bool = True,
    ) -> None:
        self.cfg = cfg or _cfg()
        self.wire = wire or Wire()
        self.catalog = ModelCatalog(
            self.cfg,
            cache=ModelCatalogCache(tmp_path / "model_catalog.json", clock=lambda: NOW),
            client_factory=self.wire.factory,
        )
        self.switched: list[ModelChoice] = []
        self.saved: list[ModelChoice] = []
        self.menus: list[ChoicePickerOverlay[ModelChoice]] = []
        self.tasks: list[Coroutine[object, object, None]] = []
        self.transient: list[str] = []
        self.console = Console(record=True, width=120)
        self.interactive = interactive

    def context(self, args: str) -> CommandContext:
        def switch(choice: ModelChoice) -> str:
            self.switched.append(choice)
            return f"model {choice.model} from the next turn"

        def save(choice: ModelChoice) -> str:
            self.saved.append(choice)
            return "Saved"

        def menu(overlay: object) -> None:
            assert isinstance(overlay, ChoicePickerOverlay)
            self.menus.append(overlay)

        return CommandContext(
            text=f"/model {args}",
            args=args,
            model="model",
            console=self.console,
            config=self.cfg,
            switch_model=switch if self.interactive else None,
            save_model=save if self.interactive else None,
            set_pending_menu=menu if self.interactive else None,
            start_task=(lambda coro: self.tasks.append(coro)) if self.interactive else None,
            model_catalog=(lambda: self.catalog) if self.interactive else None,
            transient_notify=lambda severity, text: self.transient.append(f"{severity}: {text}"),
        )

    async def run(self, args: str) -> None:
        """Run ``/model ARGS`` and every task it started."""
        assert _cmd_model(self.context(args)) is True
        queued, self.tasks = self.tasks, []
        await asyncio.gather(*queued)

    @property
    def output(self) -> str:
        return self.console.export_text(clear=False)


# ── grammar: provider and profile keep today's meaning ────────────────────────


async def test_prd266_provider_and_profile_forms_behave_as_today(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("openai")
    await harness.run("OLLAMA llama3.2")
    await harness.run("alpha")
    assert [(c.provider, c.model, c.profile) for c in harness.switched] == [
        ("openai", "gpt-4o", ""),
        ("ollama", "llama3.2", ""),
        ("openai", "gpt-4o", "alpha"),
    ]
    assert harness.wire.requests == []  # switching to a known scope never touches the network


async def test_prd266_a_model_typed_after_a_profile_is_kept(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("alpha special-model")
    (choice,) = harness.switched
    assert (choice.profile, choice.provider, choice.model) == ("alpha", "openai", "special-model")


async def test_prd266_a_profiles_own_model_is_what_a_bare_profile_switch_names(
    tmp_path: Path,
) -> None:
    cfg = _cfg()
    cfg.providers["alpha"] = ProviderProfile(
        name="alpha",
        provider="openai",
        model="alpha-pinned",
        base_url="https://alpha.example/v1",
        api_key_env="ALPHA_KEY",
    )
    harness = Harness(tmp_path, cfg=cfg)
    await harness.run("alpha")
    assert harness.switched[0].model == "alpha-pinned"


async def test_prd266_save_follows_the_switch(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("alpha special-model --save")
    assert len(harness.switched) == 1 and harness.saved == harness.switched


async def test_prd266_an_unavailable_credential_warns_and_does_not_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ALPHA_KEY")
    harness = Harness(tmp_path)
    await harness.run("alpha")
    assert harness.switched == []
    assert "ALPHA_KEY is not set" in harness.output


async def test_prd266_the_non_tui_refusal_is_unchanged(tmp_path: Path) -> None:
    harness = Harness(tmp_path, interactive=False)
    await harness.run("openai gpt-x")
    assert "/model needs the interactive TUI." in harness.output
    assert harness.switched == []


# ── bare /model <model-id> ────────────────────────────────────────────────────


async def test_prd266_bare_model_id_single_profile_switches(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("alpha.example-b")
    (choice,) = harness.switched
    assert (choice.profile, choice.provider, choice.model) == (
        "alpha",
        "openai",
        "alpha.example-b",
    )
    assert harness.menus == []
    assert {request.url.host for request in harness.wire.requests} == {
        "alpha.example",
        "beta.example",
    }
    assert harness.transient[0] == "info: Looking up alpha.example-b on 2 endpoint(s)"
    assert harness.transient[-1].startswith("success: model alpha.example-b")


async def test_prd266_bare_model_id_honours_save(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("alpha.example-a --save")
    assert len(harness.switched) == 1 and harness.saved == harness.switched


def _shared(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=["shared-model", f"only-{request.url.host}"])


async def test_prd266_bare_model_id_ambiguous_opens_picker(tmp_path: Path) -> None:
    harness = Harness(tmp_path, Wire(_shared))
    await harness.run("shared-model")
    assert harness.switched == []  # nothing switches until a row is chosen
    (overlay,) = harness.menus
    rows = overlay.picker.rows
    assert [row.label for row in rows] == ["alpha", "beta"]
    assert [row.detail.split(" ")[0] for row in rows] == ["alpha.example", "beta.example"]
    assert {row.group for row in rows} == {"shared-model"}
    overlay.select_value(rows[1].value)
    overlay.handle_key(Key.ENTER, "")
    (choice,) = harness.switched
    assert (choice.profile, choice.model) == ("beta", "shared-model")


async def test_prd266_bare_model_id_unknown_keeps_existing_error(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("no-such-model")
    assert "Unknown provider or profile 'no-such-model'." in harness.output
    assert (
        "Choose one of: anthropic, openai, ollama, litellm, chatgpt, alpha, beta." in harness.output
    )
    assert harness.switched == [] and harness.menus == []


async def test_prd266_a_second_word_after_an_unknown_first_is_still_the_old_error(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path)
    await harness.run("nope some-model")
    assert "Unknown provider or profile 'nope'." in harness.output
    assert harness.wire.requests == []


async def test_prd266_with_no_endpoint_configured_an_unknown_word_is_the_old_error_at_once(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path, cfg=AgenthiccConfig())
    assert _cmd_model(harness.context("whatever")) is True
    assert harness.tasks == [] and harness.wire.requests == []
    assert "Unknown provider or profile 'whatever'." in harness.output


async def test_prd266_provider_and_profile_namespace_beats_a_model_id(tmp_path: Path) -> None:
    cfg = _cfg()
    cfg.providers["shared-model"] = ProviderProfile(
        name="shared-model",
        provider="openai",
        base_url="https://gw.example/v1",
        api_key_env="ALPHA_KEY",
    )
    harness = Harness(tmp_path, Wire(_shared), cfg=cfg)
    await harness.run("shared-model")
    (choice,) = harness.switched
    assert choice.profile == "shared-model"  # the profile, not "the model every endpoint serves"
    assert harness.wire.requests == [] and harness.menus == []


# ── refresh and cache ─────────────────────────────────────────────────────────


async def test_prd266_refresh_forces_exactly_one_request_for_the_named_profile(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path)
    await harness.catalog.ensure("alpha")
    assert len(harness.wire.requests) == 1
    await harness.run("refresh alpha")
    assert [r.url.host for r in harness.wire.requests] == ["alpha.example", "alpha.example"]
    assert "alpha: 2 models" in harness.output


async def test_prd266_refresh_all_forces_one_request_per_configured_profile(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path)
    await harness.catalog.ensure("alpha")
    await harness.catalog.ensure("beta")
    harness.wire.requests.clear()
    await harness.run("refresh all")
    assert sorted(r.url.host for r in harness.wire.requests) == ["alpha.example", "beta.example"]


async def test_prd266_refresh_without_a_name_uses_the_active_profile(tmp_path: Path) -> None:
    cfg = _cfg()
    cfg.execution.profile = "beta"
    harness = Harness(tmp_path, cfg=cfg)
    await harness.run("refresh")
    assert [r.url.host for r in harness.wire.requests] == ["beta.example"]


async def test_prd266_refresh_with_nothing_to_refresh_says_so(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("refresh")
    assert "No model endpoint to refresh." in harness.output and harness.wire.requests == []


async def test_prd266_refresh_of_an_unknown_name_is_an_error(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.run("refresh nosuch")
    assert "No model endpoint named 'nosuch'." in harness.output and harness.wire.requests == []


async def test_prd266_refresh_reports_a_failure_without_credentials(tmp_path: Path) -> None:
    harness = Harness(tmp_path, Wire(lambda r: httpx.Response(401, text=f"{ALPHA_KEY}")))
    await harness.run("refresh alpha")
    assert "alpha: the endpoint refused the request (401)" in harness.output
    assert not any(secret in harness.output for secret in SECRETS)


async def test_prd266_cache_reports_age_and_counts_and_no_credential(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.catalog.ensure("alpha")
    await harness.run("cache")
    assert "alpha  openai  alpha.example  2 models  fetched 0s ago" in harness.output
    assert "24 hours" in harness.output
    assert not any(secret in harness.output for secret in SECRETS)


async def test_prd266_subcommands_need_the_tui(tmp_path: Path) -> None:
    for word in _MODEL_SUBCOMMANDS:
        harness = Harness(tmp_path, interactive=False)
        await harness.run(word)
        assert f"/model {word} needs the interactive TUI." in harness.output


def test_prd266_listing_and_cache_are_read_only_while_a_turn_runs() -> None:
    for args in ("", "cache", "refresh", "refresh all", "REFRESH alpha"):
        assert _model_busy_policy(args) is BusyPolicy.IMMEDIATE_READ_ONLY
    for args in ("alpha", "openai gpt-x", "some-model-id", "alpha --save"):
        assert _model_busy_policy(args) is BusyPolicy.QUEUE


# ── completions through the real trigger and composer ─────────────────────────


def _trigger(catalog: ModelCatalog | None, cfg: AgenthiccConfig) -> SlashCommandTrigger:
    return SlashCommandTrigger(
        build_builtin_registry(),
        completion_context=lambda: CompletionContext(
            config=cfg, model_catalog=(lambda: catalog) if catalog is not None else None
        ),
    )


def _values(trigger: SlashCommandTrigger, fragment: str) -> list[str]:
    matches = trigger._get_argument_matches(fragment)
    assert matches is not None
    return [match.value for match in matches]


async def test_prd266_slash_trigger_completes_model_argument(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.catalog.ensure("alpha")
    trigger = _trigger(harness.catalog, harness.cfg)

    assert _values(trigger, "model ") == [
        "/model alpha",
        "/model anthropic",
        "/model beta",
        "/model cache",
        "/model chatgpt",
        "/model litellm",
        "/model ollama",
        "/model openai",
        "/model refresh",
    ]
    assert _values(trigger, "model al") == ["/model alpha"]
    assert _values(trigger, "model alpha") == [
        "/model alpha",
        "/model alpha alpha.example-a",
        "/model alpha alpha.example-b",
    ]
    assert _values(trigger, "model alpha example-b") == ["/model alpha alpha.example-b"]
    assert _values(trigger, "model refresh a") == ["/model refresh all", "/model refresh alpha"]
    assert _values(trigger, "model ol") == ["/model ollama"]
    assert _values(trigger, "model zzz") == []


def test_prd266_a_trigger_without_a_session_context_offers_nothing_and_does_not_continue() -> None:
    trigger = SlashCommandTrigger(build_builtin_registry())
    assert _values(trigger, "model ") == []
    assert trigger.argument_need("/model") == ""  # selecting /model still opens the picker


def test_prd266_selecting_model_continues_into_argument_completion_and_needs_no_argument() -> None:
    trigger = _trigger(None, _cfg())
    assert trigger.argument_need("/model") == "completions"
    command = build_builtin_registry().get("/model")
    assert command is not None
    assert not _requires_argument(command.argument_hint)
    assert command.completions_factory is None and command.completions_with_context is not None


def test_prd266_without_a_catalog_the_scopes_are_still_offered() -> None:
    trigger = _trigger(None, _cfg())
    assert _values(trigger, "model ") == [
        "/model alpha",
        "/model anthropic",
        "/model beta",
        "/model cache",
        "/model chatgpt",
        "/model litellm",
        "/model ollama",
        "/model openai",
        "/model refresh",
    ]
    assert _values(trigger, "model alpha") == ["/model alpha"]


def test_prd266_a_failing_completer_never_breaks_the_input_loop() -> None:
    def boom() -> CompletionContext:
        raise RuntimeError("no session")

    trigger = SlashCommandTrigger(build_builtin_registry(), completion_context=boom)
    assert trigger._get_argument_matches("model ") == []


async def _composer(
    tmp_path: Path, harness: Harness
) -> tuple[UnifiedInputSession, AppState, list[str]]:
    state = AppState.create()
    bus = CommandBus()
    sent: list[str] = []
    bus.register(SendMessageCommand, lambda command: sent.append(command.text))
    triggers = TriggerManager()
    triggers.register(_trigger(harness.catalog, harness.cfg))
    session = UnifiedInputSession(
        state, bus, trigger_registry=triggers, overlay_host=OverlayHost(state), cwd=tmp_path
    )
    for char in "/model alpha":
        await session._dispatch(Key.CHAR, char)
    return session, state, sent


async def test_prd266_accept_places_text_without_switching(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    await harness.catalog.ensure("alpha")
    session, state, sent = await _composer(tmp_path, harness)
    picker = session.picker
    assert picker is not None
    assert [m.value for m in picker.matches][:2] == ["/model alpha", "/model alpha alpha.example-a"]

    await session._dispatch(Key.DOWN, "")
    await session._dispatch(Key.TAB, "")

    assert "".join(state.input.buf()) == "/model alpha alpha.example-a"
    assert state.input.cursor() == len("/model alpha alpha.example-a")  # the cursor is at the end
    assert sent == [] and harness.switched == []  # the text was placed, nothing was sent
    assert session.picker is None


async def test_prd266_enter_on_a_completion_places_text_instead_of_submitting(
    tmp_path: Path,
) -> None:
    harness = Harness(tmp_path)
    await harness.catalog.ensure("alpha")
    session, state, sent = await _composer(tmp_path, harness)

    await session._dispatch(Key.DOWN, "")
    await session._dispatch(Key.ENTER, "")

    assert "".join(state.input.buf()) == "/model alpha alpha.example-a"
    assert sent == [] and harness.switched == []

    await session._dispatch(Key.ENTER, "")  # now it is a complete line, so Enter submits it
    assert sent == ["/model alpha alpha.example-a"]
    assert harness.switched == []  # submitting is handled by the session; here nothing ran


async def test_prd266_a_fetch_that_finishes_refreshes_the_open_picker(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    session, _state, _sent = await _composer(tmp_path, harness)
    harness.catalog.bind(on_updated=session.refresh_picker)
    picker = session.picker
    assert picker is not None
    assert [m.value for m in picker.matches] == ["/model alpha"]  # cold: no model yet, no wait

    for _ in range(100):
        await asyncio.sleep(0.02)
        if len(picker.matches) > 1:
            break

    assert [m.value for m in picker.matches] == [
        "/model alpha",
        "/model alpha alpha.example-a",
        "/model alpha alpha.example-b",
    ]
    assert len(harness.wire.requests) == 1  # one request for all those keystrokes
