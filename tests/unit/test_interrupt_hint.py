"""UXR-04 FR-1/FR-2: the Esc and Ctrl+C hint says what the key does in the live context.

The hint row is computed from what is running (a plain turn, a workflow run,
subagents in the foreground or the background), the keys come from the keymap
(so a rebound key reads correctly), and the effects table in
``docs/guides/tui.md`` is printed from the same data.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from rich.text import Text

from agenthicc.config import UISettings
from agenthicc.tui.actions import (
    COMPOSER_ACTIONS,
    DEFAULT_ACTIONS,
    INTERRUPT_EFFECTS,
    InterruptContext,
    interrupt_context,
    interrupt_effects_table,
    interrupt_hint,
)
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.keymap import Keymap, load_keybindings
from agenthicc.tui.workspace.components import ComposerFrame
from agenthicc.workflows.plugin import WorkflowProgress, WorkflowRun
from tests.unit.test_status_line import _state, _workspace

pytestmark = pytest.mark.unit

_DOCS = Path(__file__).resolve().parents[2] / "docs" / "guides" / "tui.md"


def _hint(state: AppState, cols: int = 120) -> str:
    frame = ComposerFrame(state, _workspace(state).composer)
    return Text.from_markup(frame.hint_row(cols) or "").plain


def _running(state: AppState) -> AppState:
    state.conversation.begin_turn("agent", "turn-1")
    return state


def _in_workflow(state: AppState) -> AppState:
    state.workflow_run.set(WorkflowRun("run-1", "goal_flow", "x", "clarify", status="running"))
    state.workflow_progress.set(WorkflowProgress("run-1", "running"))
    return state


# ── the function: one case per context ───────────────────────────────────────


@pytest.mark.parametrize(
    ("flags", "context", "esc", "ctrl_c"),
    [
        ((False, False, False), "turn", "stop", None),
        ((True, False, False), "workflow", "pause run", "stop run"),
        ((False, True, False), "foreground_agents", "stop turn and agents", None),
        ((False, False, True), "background_agents", "stop turn (agents keep running)", None),
        # A workflow run wins: its pause and stop are what the keys do to the run.
        ((True, True, True), "workflow", "pause run", "stop run"),
        ((False, True, True), "foreground_agents", "stop turn and agents", None),
    ],
)
def test_the_hint_table_has_one_row_per_context(
    flags: tuple[bool, bool, bool], context: InterruptContext, esc: str, ctrl_c: str | None
) -> None:
    workflow, foreground, background = flags
    found = interrupt_context(
        workflow=workflow, foreground_agents=foreground, background_agents=background
    )
    assert found == context
    assert interrupt_hint("composer.interrupt", found) == esc
    assert interrupt_hint("composer.cancel", found) == ctrl_c
    assert interrupt_hint("composer.submit", found) is None


def test_ctrl_c_is_listed_only_where_it_differs_from_esc() -> None:
    listed = [name for name, effect in INTERRUPT_EFFECTS.items() if effect.ctrl_c_label]
    assert listed == ["workflow"]


# ── the hint row on screen ───────────────────────────────────────────────────


def test_a_plain_turn_has_no_ctrl_c_hint() -> None:
    hint = _hint(_running(_state()))
    assert "Esc stop" in hint and "Ctrl+C" not in hint and "pause" not in hint
    assert hint.rstrip().endswith("? shortcuts")


def test_a_workflow_run_names_both_effects() -> None:
    hint = _hint(_in_workflow(_running(_state())))
    assert "Esc pause run" in hint
    assert "Ctrl+C stop run" in hint


def test_agents_in_the_background_keep_running_and_the_hint_says_so() -> None:
    state = _running(_state())
    state.conversation.subagent_background_running.set(2)
    assert "Esc stop turn (agents keep running)" in _hint(state, 140)


def test_agents_in_the_foreground_are_stopped_with_the_turn() -> None:
    state = _running(_state())
    state.conversation.subagent_foreground.set(frozenset({"pool-1"}))
    assert "Esc stop turn and agents" in _hint(state, 140)


def test_a_paused_run_is_not_a_running_workflow() -> None:
    state = _in_workflow(_running(_state()))
    state.workflow_progress.set(WorkflowProgress("run-1", "paused"))
    hint = _hint(state)
    assert "Ctrl+C" not in hint and "Esc stop" in hint


def test_a_rebound_key_reads_correctly(tmp_path: Path) -> None:
    path = tmp_path / "keybindings.toml"
    path.write_text('[composer]\n"composer.interrupt" = ["ctrl+q"]\n', encoding="utf-8")
    loaded = load_keybindings(DEFAULT_ACTIONS, path)
    assert not loaded.errors, loaded.errors
    state = _in_workflow(_running(_state()))
    state.keymap.set(loaded.keymap)
    hint = _hint(state)
    assert "Ctrl+Q pause run" in hint and "Esc" not in hint
    assert "Ctrl+C stop run" in hint


def test_under_a_screen_reader_the_hint_is_one_plain_sentence() -> None:
    state = _in_workflow(_running(_state(ui=UISettings(screen_reader=True))))
    hint = _hint(state)
    assert "Esc pause run, Ctrl+C stop run" in hint
    assert "·" not in hint


def test_the_hint_fits_a_narrow_terminal() -> None:
    state = _in_workflow(_running(_state()))
    assert len(_hint(state, 60)) <= 60


# ── the effects table ────────────────────────────────────────────────────────


def test_every_effect_is_documented_in_the_tui_guide() -> None:
    """The table in ``docs/guides/tui.md`` is printed from ``INTERRUPT_EFFECTS``."""
    assert interrupt_effects_table() in _DOCS.read_text(encoding="utf-8")


def test_the_two_actions_are_the_composer_actions_the_keymap_binds() -> None:
    keymap = Keymap.build(COMPOSER_ACTIONS)
    assert keymap.action("composer.interrupt").keys == ("escape",)
    assert keymap.action("composer.cancel").keys == ("ctrl+c",)
