"""PRD-278: the reasoning effort is shown beside the model when one is in force."""

from __future__ import annotations

import dataclasses
import io
from pathlib import Path

import pytest
from rich.console import Console
from rich.text import Text

from agenthicc.effort import effort_indicator, effort_is_costly
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.welcome import WelcomeInfo, render_welcome
from agenthicc.tui.workspace.components import StatusLine, status_sentence

pytestmark = pytest.mark.unit


def _state(effort: str = "", model: str = "anthropic/claude-opus-4-8") -> AppState:
    state = AppState()
    state.conversation.model_name.set(model)
    state.conversation.effort.set(effort)
    return state


def _line(state: AppState, cols: int = 160) -> str:
    return Text.from_markup(StatusLine(state).markup(cols)).plain


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("", ""),
        ("none", ""),
        ("minimal", "minimal"),
        ("high", "high"),
        ("max", "max"),
        ("custom:think-hard", "custom:think-hard"),
    ],
)
def test_the_indicator_is_empty_only_for_unset_and_none(stored: str, shown: str) -> None:
    assert effort_indicator(stored) == shown


def test_a_long_custom_effort_is_bounded_and_keeps_its_marker() -> None:
    shown = effort_indicator("custom:" + "x" * 60)
    assert len(shown) == 24 and shown.startswith("custom:") and shown.endswith("…")


@pytest.mark.parametrize(
    ("stored", "costly"),
    [
        ("low", False),
        ("high", False),
        ("xhigh", True),
        ("max", True),
        ("custom:max", False),
        ("", False),
    ],
)
def test_only_the_top_rungs_are_costly(stored: str, costly: bool) -> None:
    assert effort_is_costly(stored) is costly


def test_the_status_line_shows_the_effort_after_the_model() -> None:
    line = _line(_state("high"))
    assert "high" in line
    model_at = line.index("opus")
    assert line.index("high") > model_at


@pytest.mark.parametrize("stored", ["", "none"])
def test_no_effort_leaves_the_status_line_exactly_as_it_was(stored: str) -> None:
    plain = _state("")
    assert StatusLine(_state(stored)).markup(160) == StatusLine(plain).markup(160)
    assert "effort" not in _line(_state(stored)).lower()


def test_changing_the_signal_changes_the_line_without_a_restart() -> None:
    state = _state("")
    assert "max" not in _line(state)
    state.conversation.effort.set("max")
    assert "max" in _line(state)
    state.conversation.effort.set("")
    assert "max" not in _line(state)


def test_costly_efforts_use_the_warning_tone_and_others_do_not() -> None:
    from agenthicc.tui.workspace.components import _tint

    assert _tint("warning", "max") in StatusLine(_state("max")).markup(160)
    assert _tint("muted", "high") in StatusLine(_state("high")).markup(160)
    assert _tint("warning", "high") not in StatusLine(_state("high")).markup(160)


def test_on_a_narrow_line_the_effort_goes_before_the_model() -> None:
    state = _state("custom:think-very-hard", model="openai/some-quite-long-model-name-preview")
    state.conversation.context_tokens.set(12_000)
    state.conversation.context_window.set(100_000)
    widths = list(range(160, 58, -1))
    lines = {cols: _line(state, cols) for cols in widths}
    with_model = {cols for cols in widths if "some-quite-long" in lines[cols]}
    with_effort = {cols for cols in widths if "think-very" in lines[cols]}
    assert with_effort, "the effort is shown when there is room"
    # Never the effort without the model, and some width keeps the model alone.
    assert with_effort <= with_model
    assert with_model - with_effort


def test_the_screen_reader_sentence_names_the_effort() -> None:
    assert "Effort high." in status_sentence(_state("high"))
    assert "Effort" not in status_sentence(_state(""))
    assert "Effort" not in status_sentence(_state("none"))


def _welcome(effort: str) -> str:
    info = WelcomeInfo(
        version="1.0",
        model="opus-4.8",
        provider="anthropic",
        mode="Safe",
        directory=Path("/home/me/project"),
        home=Path("/home/me"),
        effort=effort,
    )
    console = Console(width=100, file=io.StringIO(), force_terminal=False, color_system=None)
    console.print(render_welcome(info, 100))
    out = console.file.getvalue()  # type: ignore[attr-defined]
    return out


def test_the_welcome_banner_shows_the_effort_between_model_and_provider() -> None:
    shown = _welcome("high")
    assert shown.index("opus-4.8") < shown.index("high") < shown.index("anthropic")
    assert _welcome("") == _welcome("").replace("high", "")
    assert "high" not in _welcome("")


def test_set_effort_updates_the_signal_the_status_line_reads() -> None:
    from agenthicc.config import AgenthiccConfig
    from agenthicc.effort import EffortState
    from agenthicc.runners.tui_session import TUISession

    state = _state("")

    @dataclasses.dataclass
    class _Ctx:
        effort: EffortState
        cfg: AgenthiccConfig
        app_state: AppState

    @dataclasses.dataclass
    class _Session:
        _ctx: _Ctx

    session = _Session(_Ctx(EffortState(), AgenthiccConfig(), state))
    TUISession.set_effort(session, "xhigh")  # type: ignore[arg-type]
    assert state.conversation.effort() == "xhigh"
    assert "xhigh" in _line(state)

    # --effort outranks the session value: the indicator shows what turns will use.
    flagged = _Session(_Ctx(EffortState(flag="low"), AgenthiccConfig(), _state("low")))
    TUISession.set_effort(flagged, "max")  # type: ignore[arg-type]
    assert flagged._ctx.app_state.conversation.effort() == "low"
