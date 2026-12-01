"""PRD-267: the ``/effort`` command, its completion, and ``/effort save``."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from lauren_ai._transport._mock import MockTransport
from rich.console import Console

from agenthicc.commands.builtins import _cmd_effort, _effort_matches, build_builtin_registry
from agenthicc.commands.busy_policy import classify_busy_command
from agenthicc.commands.command import BusyPolicy, CommandContext
from agenthicc.config import AgenthiccConfig
from agenthicc.effort import LADDER, EffortState
from agenthicc.runners.tui_session import TUISession
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.trigger import TriggerContext
from agenthicc.tui.triggers.slash_command import SlashCommandTrigger

pytestmark = pytest.mark.unit


class _Harness:
    """A command context over a live config, with the TUI's ``set_effort`` or without it."""

    def __init__(self, *, interactive: bool = True, **inputs: str) -> None:
        self.cfg = AgenthiccConfig()
        self.state = EffortState(**inputs)
        self.cfg.execution.effort = self.state.resolution().value
        self.console = Console(record=True, width=110)
        self.notes: list[tuple[str, str]] = []
        self.interactive = interactive
        fake_session = SimpleNamespace(
            _ctx=SimpleNamespace(effort=self.state, cfg=self.cfg, app_state=AppState())
        )
        self._set = lambda value: TUISession.set_effort(fake_session, value)  # type: ignore[arg-type]

    def run(self, args: str = "") -> str:
        """Run ``/effort ARGS``; return everything it printed or said."""
        ctx = CommandContext(
            text=f"/effort {args}".strip(),
            args=args,
            model="model",
            console=self.console,
            config=self.cfg,
            effort=self.state,
            set_effort=self._set if self.interactive else None,
            transient_notify=lambda severity, text: self.notes.append((severity, text)),
        )
        assert _cmd_effort(ctx) is True
        printed = self.console.export_text(clear=True)
        return "\n".join([printed, *(text for _, text in self.notes)])


# ── registration and completion ───────────────────────────────────────────────


def test_prd267_effort_command_registered_and_reports_source() -> None:
    command = build_builtin_registry().get("/effort")
    assert command is not None
    assert command.group == "Configuration"
    assert command.argument_hint == "[LEVEL | custom STRING | save]"
    assert command.completions_factory is _effort_matches
    resolver = command.busy_policy_resolver
    assert resolver is not None
    assert resolver("") is BusyPolicy.IMMEDIATE_READ_ONLY
    assert resolver("high") is BusyPolicy.IMMEDIATE_CONTROL
    assert resolver("custom Ultra") is BusyPolicy.IMMEDIATE_CONTROL
    assert resolver("save") is BusyPolicy.QUEUE
    assert resolver("--save") is BusyPolicy.QUEUE


def test_prd267_completion_is_in_ladder_order_then_custom_and_save() -> None:
    assert _effort_matches("") == [*LADDER, "custom", "save"]
    assert _effort_matches("m") == ["minimal", "medium", "max"]
    assert _effort_matches("X") == ["xhigh"]
    assert _effort_matches("cu") == ["custom"]
    assert _effort_matches("zzz") == []


def test_prd267_the_command_is_visible_to_the_picker_and_its_busy_lane_is_right() -> None:
    registry = build_builtin_registry()
    trigger = SlashCommandTrigger(registry)

    idle = {item.value for item in trigger.get_matches("eff", TriggerContext(cwd=Path(".")))}
    busy = {
        item.value: item
        for item in trigger.get_matches("eff", TriggerContext(cwd=Path("."), busy=True))
    }

    assert "/effort" in idle
    assert "[runs now]" in busy["/effort"].detail  # the argument-free report is read-only
    assert classify_busy_command("/effort", registry).policy is BusyPolicy.IMMEDIATE_READ_ONLY
    # A change runs at once and reaches the running turn's next provider request.
    assert classify_busy_command("/effort high", registry).policy is BusyPolicy.IMMEDIATE_CONTROL
    assert (
        classify_busy_command("/effort custom Ultra", registry).policy
        is BusyPolicy.IMMEDIATE_CONTROL
    )
    # Writing the configuration file waits for the turn to end.
    assert classify_busy_command("/effort save", registry).policy is BusyPolicy.QUEUE
    assert classify_busy_command("/effort --save", registry).policy is BusyPolicy.QUEUE


# ── reporting ─────────────────────────────────────────────────────────────────


def test_prd267_nothing_set_reports_that_and_marks_no_row() -> None:
    out = _Harness().run()
    assert "not set" in out
    assert not any(line.startswith("*") for line in out.splitlines())
    ladder = [line.strip() for line in out.splitlines() if line.strip() in LADDER]
    assert ladder == list(LADDER)  # in ladder order, not alphabetical


@pytest.mark.parametrize(
    ("inputs", "value", "source"),
    [
        ({"config": "medium"}, "medium", "config"),
        ({"session": "low", "config": "medium"}, "low", "session"),
        ({"flag": "xhigh", "config": "medium"}, "xhigh", "--effort"),
    ],
)
def test_prd267_the_active_value_and_its_source_are_shown(
    inputs: dict[str, str], value: str, source: str
) -> None:
    out = _Harness(**inputs).run()
    assert f"Reasoning effort: {value} (from {source})" in out
    assert f"* {value}" in out
    assert sum(line.startswith("*") for line in out.splitlines()) == 1


def test_prd267_a_flag_that_overrides_the_session_says_so() -> None:
    out = _Harness(flag="max", session="low").run()
    assert "max (from --effort)" in out
    assert "--effort wins over the session value low until restart" in out


def test_prd267_a_custom_value_is_marked_and_shown_whole() -> None:
    out = _Harness(session="custom:Ultra").run()
    assert "custom:Ultra (from session)" in out
    assert "* custom:Ultra" in out


def test_prd267_reporting_works_outside_the_tui() -> None:
    out = _Harness(interactive=False, config="high").run()
    assert "high (from config)" in out


# ── changing the session ──────────────────────────────────────────────────────


def test_prd267_a_level_applies_from_the_next_request_and_says_where_it_came_from() -> None:
    harness = _Harness(config="low")
    out = harness.run("xhigh")
    assert "xhigh (from session) applies from the next provider request" in out
    assert "in a running turn too" in out
    assert harness.cfg.execution.effort == "xhigh"
    options = harness.cfg.execution.turn_request_options(MockTransport())
    assert options.provider == {"reasoning_effort": "xhigh"}  # type: ignore[union-attr]


def test_a_level_on_anthropic_says_the_prompt_cache_restarts() -> None:
    harness = _Harness(config="low")
    harness.cfg.execution.provider = "anthropic"
    out = harness.run("high")
    assert "Anthropic's prompt cache restarts" in out
    assert "full input price" in out


def test_a_level_on_another_provider_makes_no_cache_claim() -> None:
    harness = _Harness(config="low")
    harness.cfg.execution.provider = "openai"
    assert "cache" not in harness.run("high")


def test_setting_the_value_already_in_force_says_it_is_unchanged() -> None:
    harness = _Harness(config="high")
    harness.cfg.execution.provider = "anthropic"
    out = harness.run("high")
    assert "high (from session) is unchanged" in out
    assert "cache" not in out


def test_prd267_a_level_is_case_insensitive() -> None:
    harness = _Harness()
    harness.run("  HIGH ")
    assert harness.cfg.execution.effort == "high"


def test_prd267_custom_is_forwarded_verbatim() -> None:
    harness = _Harness()
    harness.run("custom Ultra.2")
    assert harness.state.session == "custom:Ultra.2"
    options = harness.cfg.execution.turn_request_options(MockTransport())
    assert options.provider == {"reasoning_effort": "Ultra.2"}  # type: ignore[union-attr]


@pytest.mark.parametrize("args", ["bogus", "custom", "custom a b", "custom:", "custom é"])
def test_prd267_a_bad_value_changes_nothing_and_says_why_in_one_line(args: str) -> None:
    harness = _Harness(config="low")
    out = harness.run(args)
    assert harness.state.session == ""
    assert harness.cfg.execution.effort == "low"
    assert "effort must be one of" in out or "custom effort" in out
    assert "é" not in out


def test_prd267_the_flag_still_wins_and_the_command_says_so() -> None:
    harness = _Harness(flag="max")
    out = harness.run("low")
    assert harness.state.session == "low"  # recorded, not dropped silently
    assert harness.cfg.execution.effort == "max"  # but the flag is what turns send
    assert "--effort max wins until restart" in out
    assert "--effort wins over the session value low" in harness.run()


def test_prd267_changing_outside_the_tui_is_refused_with_the_way_out() -> None:
    harness = _Harness(interactive=False, config="low")
    out = harness.run("high")
    assert "needs the interactive TUI" in out
    assert harness.state.session == ""
    assert harness.cfg.execution.effort == "low"


# ── saving ────────────────────────────────────────────────────────────────────


@pytest.fixture
def user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home" / "agenthicc.toml"
    monkeypatch.setattr("agenthicc.config.USER_CONFIG_CANDIDATES", [path])
    return path


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("word", ["save", "--save", "SAVE"])
def test_prd267_effort_save_writes_one_line(user_config: Path, word: str) -> None:
    harness = _Harness(session="high")
    out = harness.run(word)
    assert user_config.read_text(encoding="utf-8") == '[execution]\neffort = "high"\n'
    assert "Saved effort high (from session)" in out and str(user_config) in out
    assert harness.state.config == "high"  # the session now reports it as its own config
    assert harness.state.resolution().value == "high"


def test_prd267_save_with_no_prior_change_saves_the_active_value_whatever_its_source(
    user_config: Path,
) -> None:
    harness = _Harness(flag="max")
    out = harness.run("save")
    assert user_config.read_text(encoding="utf-8") == '[execution]\neffort = "max"\n'
    assert "Saved effort max (from --effort)" in out


def test_prd267_a_custom_value_is_saved_whole_and_loads_back(user_config: Path) -> None:
    from agenthicc.config import load_config

    _Harness(session="custom:Ultra-2").run("save")
    assert 'effort = "custom:Ultra-2"' in user_config.read_text(encoding="utf-8")
    loaded = load_config(project_path=user_config, user_path=user_config)
    assert loaded.execution.effort == "custom:Ultra-2"


def test_prd267_save_keeps_comments_order_and_other_tables(user_config: Path) -> None:
    user_config.parent.mkdir(parents=True)
    before = (
        "# my settings\n"
        "[ui]\n"
        'theme = "dark"  # keep\n'
        "\n"
        "[execution]\n"
        "# pick a provider\n"
        'provider = "openai"\n'
        "max_agent_turns = 50\n"
        "\n"
        "[memory]\n"
        "x = 1\n"
    )
    user_config.write_text(before, encoding="utf-8")

    _Harness(session="low").run("save")

    after = user_config.read_text(encoding="utf-8").splitlines()
    assert [line for line in after if line != 'effort = "low"'] == before.splitlines()
    assert after.index('effort = "low"') < after.index("[memory]")  # inside [execution]


def test_prd267_save_replaces_an_existing_effort_line_and_nothing_else(user_config: Path) -> None:
    user_config.parent.mkdir(parents=True)
    user_config.write_text('[execution]\nmodel = "m"\neffort = "none"\nx = 1\n', encoding="utf-8")

    _Harness(session="high").run("save")

    assert user_config.read_text(encoding="utf-8") == (
        '[execution]\nmodel = "m"\neffort = "high"\nx = 1\n'
    )


def test_prd267_save_appends_a_missing_table_to_a_file_without_a_trailing_newline(
    user_config: Path,
) -> None:
    user_config.parent.mkdir(parents=True)
    user_config.write_bytes(b'[ui]\ntheme = "dark"')  # no trailing newline

    _Harness(session="high").run("save")

    assert user_config.read_text(encoding="utf-8") == (
        '[ui]\ntheme = "dark"\n\n[execution]\neffort = "high"\n'
    )


def test_prd267_save_on_a_crlf_file_changes_the_effort_line_and_normalises_line_endings(
    user_config: Path,
) -> None:
    """``save_config_value`` writes ``\\n`` throughout; every line's text is otherwise kept."""
    user_config.parent.mkdir(parents=True)
    user_config.write_bytes(b'[ui]\r\ntheme = "dark"\r\n[execution]\r\nmodel = "m"\r\n')

    _Harness(session="high").run("save")

    lines = user_config.read_bytes().decode().splitlines()
    assert lines == ["[ui]", 'theme = "dark"', "[execution]", 'model = "m"', 'effort = "high"']


def test_prd267_save_with_nothing_set_writes_nothing(user_config: Path) -> None:
    out = _Harness().run("save")
    assert "nothing to save" in out
    assert not user_config.exists()


def test_prd267_a_save_failure_is_reported_not_raised(
    user_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> Path:
        raise OSError("read-only file system")

    monkeypatch.setattr("agenthicc.tui.preferences.save_config_value", refuse)
    harness = _Harness(session="high")
    assert "Could not save the effort: read-only file system" in harness.run("save")
    assert harness.state.config == ""


def test_prd267_effort_without_save_leaves_config_byte_identical(user_config: Path) -> None:
    user_config.parent.mkdir(parents=True)
    user_config.write_text('# keep\n[execution]\nmodel = "m"\n', encoding="utf-8")
    before = _sha(user_config)

    harness = _Harness(flag="max", config="low")
    harness.run()
    harness.run("high")
    harness.run("custom Ultra")
    harness.run("bogus")

    assert _sha(user_config) == before
