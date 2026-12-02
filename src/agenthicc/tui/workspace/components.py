"""The live region's components: StatusLine, ComposerComponent, ComposerFrame (TUX-02).

The live region below the transcript is the composer in its frame, one status
line and at most one hint row::

    ╭─ fix flaky scheduler test ─────────────────────────────── Safe ─╮
    │ ❯ ask, or type / for commands, @ for files                      │
    ╰─────────────────────────────────────────────────────────────────╯
     ● Idle · opus-4.8 · ctx 12% ▰▱▱▱▱ · 2 sessions need you ←   /help

- :class:`StatusLine` lays out segments in a fixed priority order and drops
  the lowest ones (never cutting a word) when the line is too narrow. Its
  segments are rebuilt only when a signal they read changes; a spinner frame
  re-renders the state segment alone.
- :class:`ComposerFrame` draws the composer in a rounded box (or between two
  rules) whose top border carries the session title and the mode badge, and
  owns the contextual hint row.
- :class:`ComposerComponent` folds the prompt at the frame's inner width.

Status and frame rows are markup strings; the workspace renders each distinct
string once per width and theme and reuses it (AGX-11). Every colour is a
theme token and every non-ASCII character a theme glyph (TUX-01).
"""

from __future__ import annotations

import functools
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.markup import escape
from rich.segment import Segment
from rich.style import Style

from agenthicc.tui.actions import interrupt_context, interrupt_hint
from agenthicc.tui.preferences import ui_settings as _ui
from agenthicc.tui.theme import Theme, current_theme, glyphs, palette, style
from agenthicc.tui.workspace.formatters import (
    compact_token_count,
    context_band,
    context_percent,
    cost_text,
    meter_cells,
    METER_CELLS,
    pool_status_counts,
    short_model,
    spoken_model,
)

if TYPE_CHECKING:
    from rich.console import Console, ConsoleOptions, RenderableType
    from rich.text import Text

    from agenthicc.runners.startup import StartupCoordinator
    from agenthicc.tui.actions import InterruptContext
    from agenthicc.tui.conversation_store import AppState
    from agenthicc.tui.workspace.live_region import Line

__all__ = [
    "PLACEHOLDER",
    "ComposerComponent",
    "ComposerFrame",
    "StatusLine",
    "status_sentence",
]

#: The empty composer's muted, dimmed placeholder, then shorter forms for narrow frames.
PLACEHOLDER = (
    "ask, or type / for commands, @ for files",
    "ask, or type / for commands",
    "ask",
)
#: The frame title before the session has one.
UNTITLED = "new session"

# Below these widths the layout degrades (TUX-02 §2.5).
_RULES_BELOW = 60
_STATE_ONLY_BELOW = 40
#: Priority of the lowest segment still shown below ``_RULES_BELOW`` columns.
_NARROW_PRIORITY = 3
#: Segments from this priority on are dropped before anything is shortened.
_DROP_FIRST = 4

_MODE_TOKENS = {"safe": "mode_safe", "plan": "mode_plan", "yolo": "mode_yolo"}


def _get_cols() -> int:
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 80


def _fmt_elapsed(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    return f"{s // 60}m {s % 60}s"


def _cached_elapsed(conv: object, *, total_activity: bool = True) -> float:
    """Read a cached duration without deriving time during rendering.

    ``activity_elapsed_s`` spans consecutive internal LLM turns until the
    outer TUI activity returns to IDLE. Waiting overlays use the per-turn
    display clock so their content stays stable while the user answers.
    """
    names = (
        ("activity_elapsed_s", "display_elapsed_s") if total_activity else ("display_elapsed_s",)
    )
    for name in names:
        value = getattr(conv, name, None)
        value = value() if callable(value) else value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return 0.0


def _fit(markup: str, cols: int) -> str:
    from agenthicc.tui.rendering import fit, visible_len

    if visible_len(markup) > cols:
        return fit(markup, cols)
    return markup


def _vlen(markup: str) -> int:
    from agenthicc.tui.rendering import visible_len

    return visible_len(markup)


def _signal(owner: object, name: str) -> object:
    value = getattr(owner, name, None)
    return value() if callable(value) else value


def _signal_text(conv: object, name: str, default: str = "") -> str:
    value = _signal(conv, name)
    return value if isinstance(value, str) else default


def _signal_int(conv: object, name: str, default: int = 0) -> int:
    value = _signal(conv, name)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _signal_float(conv: object, name: str, default: float = 0.0) -> float:
    value = _signal(conv, name)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _signal_bool(owner: object, name: str) -> bool:
    return _signal(owner, name) is True


def _tint(token: str, text: str, *, bold: bool = False) -> str:
    """*text* (markup) in the colour of *token*; plain when the token is empty."""
    value = getattr(palette(), token)
    attributes = " ".join(
        part for part in ("bold" if bold else "", value) if part not in ("", "none")
    )
    return f"[{attributes}]{text}[/]" if attributes else text


def _mode_token(name: str) -> str:
    return _MODE_TOKENS.get(name.lower(), "accent")


def _reader(app_state: object) -> bool:
    ui = _ui(app_state)
    return ui is not None and ui.screen_reader


def _animated(app_state: object) -> bool:
    ui = _ui(app_state)
    return ui is None or ui.animated


# ── StatusLine ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Form:
    markup: str
    width: int


def _form(markup: str) -> _Form:
    return _Form(markup, _vlen(markup))


@dataclass(frozen=True, slots=True)
class _Part:
    """One status segment: its priority and its forms, longest first."""

    priority: int
    forms: tuple[_Form, ...]
    #: The user command's output: cropped, rather than dropped, to fit.
    croppable: bool = False


@dataclass(frozen=True, slots=True)
class _WorkflowSegment:
    """The workflow segment's facts (UXR-04): a phase of the plan, and an attempt at it."""

    name: str
    #: 1-based position of the phase in the plan, and how many phases the plan has.
    phase_number: int
    phase_count: int
    phase: str
    #: ``running``, ``paused`` (by the person) or ``stopped`` (a failure or a cancelled turn).
    state: str
    #: The attempt in progress at this phase and the attempts allowed; ``0`` before one is counted.
    attempt: int = 0
    attempt_limit: int = 0


@dataclass(frozen=True, slots=True)
class _Inputs:
    """Everything the static segments (2–7) read: their cache key."""

    reader: bool
    needs_you: int
    hub_key: str
    background_running: int
    subagent_status: tuple[str, ...]
    dnd: bool
    context_tokens: int
    context_window: int
    model: str
    #: The reasoning effort shown beside the model (PRD-278); empty shows nothing.
    effort: str
    #: The session runs on the ChatGPT plan (PRD-268): the line says so beside the model.
    plan_usage: bool
    workers: tuple[int, int] | None
    #: The running, paused or stopped workflow run.
    workflow: _WorkflowSegment | None
    workflow_stack_label: str
    staged_authored_sets: int
    #: Enabled MCP servers that are failed or need sign-in (MCP-01).
    mcp_attention: int
    startup: str
    terminal_count: int
    usage_status: str
    tokens: tuple[int, int]
    cost: str
    branch: str
    dirty: bool
    user_line: str
    theme: Theme


def _hub_key(app_state: AppState) -> str:
    from agenthicc.tui.keymap import KeymapError, display_key

    try:
        keys = app_state.keymap().action("agents.open_hub").keys
    except (KeymapError, AttributeError, TypeError):
        return ""
    if not isinstance(keys, tuple) or not all(isinstance(key, str) for key in keys):
        return ""
    if "left_on_empty" in keys:
        return glyphs().left
    return display_key(keys[0]) if keys else ""


@functools.lru_cache(maxsize=64)
def _static_parts(inputs: _Inputs) -> tuple[_Part, ...]:
    """Segments 2–7 for *inputs* (rebuilt only when one of them changes)."""
    from agenthicc.tui.attention_labels import sessions_need_you

    g = inputs.theme.glyphs
    reader = inputs.reader
    parts: list[_Part] = []

    # 2. Background sessions that need the user (AGX-10).
    if inputs.needs_you:
        n = inputs.needs_you
        if reader:
            parts.append(_Part(2, (_form(sessions_need_you(n)),)))
        else:
            key = f" {escape(inputs.hub_key)}" if inputs.hub_key else ""
            parts.append(
                _Part(
                    2,
                    tuple(
                        _form(_tint("warning", f"{g.diamond} {label}{key}", bold=True))
                        for label in (
                            sessions_need_you(n),
                            sessions_need_you(n, "short"),
                            sessions_need_you(n, "bare"),
                        )
                    ),
                )
            )

    # 2. The running workflow and its phase (operator request): kept with the
    # state and attention, shortened rather than dropped when the line is narrow.
    if inputs.workflow is not None:
        parts.append(_workflow_part(inputs.workflow, reader))
    for label in inputs.subagent_status:
        parts.append(
            _Part(2, (_form(escape(label) if reader else _tint("muted", f"{g.diamond} {label}")),))
        )

    # 2. An enabled MCP server is failed or needs sign-in (MCP-01). Like the attention
    # segment above it, a user status-line command does not replace it: it is an alert.
    if inputs.mcp_attention:
        if reader:
            parts.append(_Part(2, (_form("an MCP server needs attention"),)))
        else:
            parts.append(
                _Part(
                    2,
                    (
                        _form(_tint("danger", f"mcp {g.fail}", bold=True)),
                        _form(_tint("danger", g.fail, bold=True)),
                    ),
                )
            )

    if inputs.user_line:
        # 3–7 replaced by the user's status-line command (TUX-02 §2.3).
        from rich.text import Text

        parts.append(_Part(3, (_form(Text.from_ansi(inputs.user_line).markup),), croppable=True))
    else:
        parts.extend(_builtin_parts(inputs))
    return tuple(sorted(parts, key=lambda part: part.priority))


def workflow_phase_title(phase: str) -> str:
    """``decide_goals`` as the status line and the pause and resume rows write it: ``Decide goals``."""
    text = phase.replace("_", " ")
    return text[:1].upper() + text[1:]


def _workflow_part(workflow: _WorkflowSegment, reader: bool) -> _Part:
    """``workflow auto › Finalize goals phase 3 of 5, attempt 2 of 5`` and shorter forms (priority 2).

    ``phase 3 of 5`` counts the phases of the plan; ``attempt 2 of 5`` counts the
    tries at this phase (shown from the second). The words say which is which.
    A run the person paused says ``paused``; one that stopped says ``stopped``.
    """
    phase_text = workflow_phase_title(workflow.phase)
    step = (
        f"phase {workflow.phase_number} of {workflow.phase_count}" if workflow.phase_count else ""
    )
    attempt = (
        f"attempt {workflow.attempt} of {workflow.attempt_limit}"
        if workflow.attempt > 1 and workflow.attempt_limit
        else ""
    )
    state = workflow.state if workflow.state in ("paused", "stopped") else ""
    if reader:
        sentence = f"workflow {workflow.name}"
        for part in (step, phase_text, attempt, state):
            if part:
                sentence += f", {part}"
        return _Part(2, (_form(escape(sentence)),))
    g = glyphs()
    head = _tint("info", f"{g.diamond} ") + _tint("info", escape(workflow.name), bold=True)
    tail = _tint("muted", f" {step}") if step else ""
    forms: list[str] = []
    if phase_text:
        where = f"{head} {_tint('info', g.right)} {_tint('info', escape(phase_text))}"
        if attempt:
            forms.append(f"{where}{tail}{_tint('muted', f', {attempt}')}")
        forms.append(f"{where}{tail}")
        forms.append(f"{_tint('info', escape(phase_text))}{tail}")
    forms.append(f"{head}{tail}")
    if state:
        mark = _tint("danger" if state == "stopped" else "warning", f" {g.sep} {state}")
        forms = [form + mark for form in forms]
    return _Part(2, tuple(_form(form) for form in forms))


def _builtin_parts(inputs: _Inputs) -> list[_Part]:
    from agenthicc.tui.attention_labels import sessions_running

    g = inputs.theme.glyphs
    reader = inputs.reader
    parts: list[_Part] = []

    # 3. Context meter.
    percent = context_percent(inputs.context_tokens, inputs.context_window)
    if percent is not None:
        if reader:
            parts.append(_Part(3, (_form(f"context {percent}%"),)))
        else:
            cells = meter_cells(percent)
            bar = g.meter_full * cells + g.meter_empty * (METER_CELLS - cells)
            band = context_band(percent)
            text = _tint("muted", "ctx") + " " + _tint(band, f"{percent}%")
            parts.append(_Part(3, (_form(f"{text} {_tint(band, bar)}"), _form(text))))

    # 4. Model.
    if inputs.model:
        parts.append(_Part(4, (_form(_tint("muted", escape(inputs.model))),)))

    # 4. Reasoning effort, when one is in force (PRD-278). After the model, so it
    # is dropped before the model when the line is narrow.
    if inputs.effort:
        from agenthicc.effort import effort_is_costly

        tone = "warning" if effort_is_costly(inputs.effort) else "muted"
        label = f"effort {inputs.effort}" if reader else inputs.effort
        parts.append(_Part(4, (_form(label if reader else _tint(tone, escape(label))),)))

    # 4. The ChatGPT plan, when the session is billed to it (PRD-268). It stays when the
    # effort is dropped: OpenAI's UI guidance asks for the indicator.
    if inputs.plan_usage:
        label = "using ChatGPT plan" if reader else "Using ChatGPT plan"
        parts.append(_Part(4, (_form(label if reader else _tint("info", label)),)))

    # 5. Workers, workflow phase, background sessions, startup, terminals.
    if inputs.workers is not None:
        done, total = inputs.workers
        label = f"{done} of {total} workers" if reader else f"{done}/{total} workers"
        parts.append(_Part(5, (_form(label if reader else _tint("agent", label)),)))
    if inputs.workflow_stack_label:
        parts.append(
            _Part(5, (_form(_tint("info", f"workflow {escape(inputs.workflow_stack_label)}")),))
        )
    if inputs.staged_authored_sets:
        count = inputs.staged_authored_sets
        label = f"{count} staged"
        parts.append(
            _Part(5, (_form(label if reader else _tint("warning", f"{g.diamond} {label}")),))
        )
    if inputs.terminal_count:
        word = "terminal" if inputs.terminal_count == 1 else "terminals"
        parts.append(_Part(5, (_form(_tint("muted", f"{inputs.terminal_count} {word} running")),)))
    if inputs.background_running:
        n = inputs.background_running
        parts.append(
            _Part(
                5,
                tuple(
                    _form(label if reader else _tint("info", f"{g.bullet} {label}"))
                    for label in (sessions_running(n), sessions_running(n, "short"))
                ),
            )
        )
    if inputs.dnd:
        parts.append(
            _Part(5, (_form(_tint("muted", "do not disturb")), _form(_tint("muted", "dnd"))))
        )
    if inputs.startup:
        parts.append(_Part(5, (_form(_tint("muted", escape(inputs.startup))),)))

    # 6. Tokens and cost, only as reported.
    if inputs.usage_status in {"complete", "partial"} and any(inputs.tokens):
        tokens_in, tokens_out = inputs.tokens
        approx = "about " if reader else g.approx
        partial = approx if inputs.usage_status == "partial" else ""
        if reader:
            label = f"{partial}{tokens_in:,} tokens in, {tokens_out:,} out"
        else:
            label = (
                f"{partial}{g.up}{compact_token_count(tokens_in)} "
                f"{g.down}{compact_token_count(tokens_out)}"
            )
        parts.append(_Part(6, (_form(_tint("muted", label)),)))
    if inputs.cost:
        parts.append(_Part(6, (_form(_tint("muted", escape(inputs.cost))),)))

    # 7. Git branch and dirty mark.
    if inputs.branch:
        mark = "*" if inputs.dirty else ""
        label = (
            f"branch {inputs.branch}{' modified' if mark else ''}"
            if reader
            else f"{inputs.branch}{mark}"
        )
        parts.append(_Part(7, (_form(_tint("muted", escape(label))),)))
    return parts


def _layout(
    state: Sequence[_Form],
    parts: Sequence[_Part],
    right: _Form | None,
    sep_width: int,
    cols: int,
    room: int,
) -> tuple[int, list[tuple[int, int]], bool, int]:
    """Choose what fits *room* cells of a *cols*-wide terminal.

    Returns the state form, the ``(part, form)`` pairs shown, whether the
    right-hand hint shows, and the cells left over.
    """
    if cols < _STATE_ONLY_BELOW:
        visible = []
    elif cols < _RULES_BELOW:
        visible = [i for i, part in enumerate(parts) if part.priority <= _NARROW_PRIORITY]
    else:
        visible = list(range(len(parts)))
    show_right = right is not None and cols >= _RULES_BELOW
    chosen = dict.fromkeys(visible, 0)
    state_form = 0

    def width() -> int:
        total = state[state_form].width
        total += sum(sep_width + parts[i].forms[chosen[i]].width for i in visible)
        if show_right and right is not None:
            total += 2 + right.width
        return total

    while width() > room:
        if visible and parts[visible[-1]].priority >= _DROP_FIRST:
            chosen.pop(visible.pop())
            continue
        if show_right:
            show_right = False
            continue
        shortened = next(
            (i for i in reversed(visible) if chosen[i] + 1 < len(parts[i].forms)), None
        )
        if shortened is not None:
            chosen[shortened] += 1
            continue
        if state_form + 1 < len(state):
            state_form += 1
            continue
        if visible:
            chosen.pop(visible.pop())
            continue
        break
    return state_form, [(i, chosen[i]) for i in visible], show_right, room - width()


def _sweep(word: str, frame: int) -> str:
    """*word* as markup with one bold letter that moves back and forth per frame."""
    n = len(word)
    cycle = 2 * (n - 1)
    pos = frame % cycle if cycle > 0 else 0
    if pos >= n:
        pos = cycle - pos
    return "".join(
        f"[bold]{escape(ch)}[/bold]" if index == pos else escape(ch)
        for index, ch in enumerate(word)
    )


class StatusLine:
    """One prioritised status row (TUX-02 §2.1)."""

    def __init__(self, app_state: AppState, startup: StartupCoordinator | None = None) -> None:
        self._state = app_state
        self._startup = startup

    def height(self, cols: int) -> int:
        """The rows the status line occupies: always one."""
        return 1

    def render(self) -> RenderableType:
        from rich.text import Text

        return Text.from_markup(self.markup(_get_cols()), emoji=False)

    # ── state (segment 1, the only animated one) ─────────────────────────────

    def _state_forms(self, reader: bool) -> tuple[_Form, ...]:
        app = self._state
        conv = app.conversation
        g = glyphs()
        frame = _signal_int(conv, "frame")
        spinner = g.spinner[frame % len(g.spinner)] if _animated(app) else g.bullet

        joiner = ", " if reader else f" {g.sep} "

        def forms(
            token: str,
            lead: str,
            words: Sequence[str],
            extras: Sequence[str] = (),
            *,
            sweep: bool = False,
        ) -> tuple[_Form, ...]:
            """Each word, longest first, with its muted extras (elapsed, tokens) dropped last-first."""
            out: list[_Form] = []
            for position, text in enumerate(words):
                # Only the longest word keeps the extras: shorter ones are the fallbacks.
                tails = range(len(extras), -1, -1) if position == 0 else (0,)
                for keep in tails:
                    tail = "".join(f"{joiner}{extra}" for extra in extras[:keep])
                    if reader:
                        out.append(_form(escape(f"{text}{tail}")))
                        continue
                    word = _sweep(text, frame) if sweep and _animated(app) else escape(text)
                    body = _tint(token, word) + (_tint("muted", tail) if tail else "")
                    out.append(_form(f"{_tint(token, lead)} {body}" if lead else body))
            return tuple(out)

        if _signal_bool(conv, "terminal_waiting"):
            label = _signal_text(conv, "terminal_wait_label") or "terminal"
            elapsed = _fmt_elapsed(_signal_float(conv, "terminal_wait_elapsed_s"))
            return forms(
                "info",
                spinner,
                (f"Waiting for terminal: {label}", "Waiting for terminal", "Waiting"),
                (elapsed,),
            )
        pending = _signal(app, "pending_approval")
        if pending is not None:
            reason = _waiting_reason(pending)
            full = f"Waiting for you{joiner}{reason}" if reason else "Waiting for you"
            return forms("warning", g.diamond, (full, "Waiting for you", "Waiting"))
        if _signal_bool(conv, "transcript_loading"):
            # The frame clock does not run while idle: a still bullet, no spinner.
            return forms("info", g.bullet, ("Loading transcript", "Loading"))
        # Elapsed time is muted and appears after 3 s; the token count after 10 s (TUX-10).
        elapsed = _fmt_elapsed(_cached_elapsed(conv))
        agent_state = _signal(conv, "agent_state")
        name = str(getattr(agent_state, "name", "IDLE")).lower()
        if name in ("running", "thinking"):
            extras = _extras(conv, elapsed, reader)
            if _signal(conv, "retry") is not None:
                # The live retry line says what, which try and how long (PRD-277).
                return forms("warning", spinner, ("Retrying",))
            agents = _working_agents(conv)
            if agents:
                text = f"Working with {agents} agent{'s' if agents != 1 else ''}"
                return forms("agent", spinner, (text, "Working"), extras)
            activity = _tool_activity(conv, name == "running")
            if activity is not None:
                verb, target = activity
                words = _activity_words(verb, target, reader, g.ellipsis)
                return forms("info", spinner, words, extras)
        if name == "thinking":
            # The turning flower and one bold letter sweeping across the word;
            # ``Writing`` while the answer's text is arriving (UXR-03).
            word = "Writing" if _signal_bool(conv, "answer_flowing") else "Thinking"
            return forms("warning", spinner, (word,), _extras(conv, elapsed, reader), sweep=True)
        if name == "recovering":
            return forms("danger", spinner, ("Recovering",), _extras(conv, elapsed, reader))
        if name == "error":
            return forms("danger", g.fail, ("Error",))
        return forms("success", g.bullet, ("Idle",))

    # ── segments 2–7 ─────────────────────────────────────────────────────────

    def _inputs(self, reader: bool) -> _Inputs:
        app = self._state
        conv = app.conversation
        pool = _signal(conv, "subagent_pool_state")
        workers: tuple[int, int] | None = None
        if pool is not None:
            from agenthicc.subagents.pool import SubagentPoolState

            if isinstance(pool, SubagentPoolState):
                counts = pool_status_counts(pool)
                if counts.running + counts.queued + counts.needs_input > 0:
                    workers = (counts.done, pool.total)
        run = _signal(app, "workflow_run")
        workflow: _WorkflowSegment | None = None
        model = _signal_text(conv, "model_name")
        if run is not None:
            from agenthicc.workflows.plugin import WorkflowProgress, WorkflowRun

            if isinstance(run, WorkflowRun):
                # The handle's lifecycle is the authority on paused versus stopped
                # (UXR-04); runners that publish ``run.status`` themselves are the
                # fallback for a run that has no handle.
                progress = _signal(app, "workflow_progress")
                state: str
                if isinstance(progress, WorkflowProgress) and progress.run_id == run.run_id:
                    state = "done" if run.status == "complete" else progress.state
                    attempt, attempt_limit = progress.attempt, progress.attempt_limit
                else:
                    state = run.status if run.status in ("running", "paused") else "done"
                    attempt = attempt_limit = 0
                if state in ("running", "paused", "stopped"):
                    workflow = _WorkflowSegment(
                        run.workflow_name,
                        run.current_phase_index + 1,
                        run.total_phases,
                        run.current_phase or "",
                        state,
                        attempt,
                        attempt_limit,
                    )
                    if run.current_phase_model:
                        model = run.current_phase_model
        from agenthicc.config import ExecutionSettings
        from agenthicc.effort import effort_indicator

        usage_status = _signal_text(conv, "usage_status", "unavailable")
        frames = conv.workflow_stack()
        stack_label = f" {glyphs().right} ".join(frame.workflow_name for frame in frames)
        if len(frames) > 1 and workflow is not None and workflow.name == frames[-1].workflow_name:
            workflow = replace(workflow, name=stack_label)
            stack_label = ""
        elif frames and frames[-1].phase:
            stack_label += f" {glyphs().sep} {frames[-1].phase}"
        subagent_status: list[str] = []
        if count := conv.subagent_background_running():
            subagent_status.append(f"{count} running")
        if conv.subagent_wake_paused():
            subagent_status.append("subagent wakes paused")
        elif count := conv.subagent_finished_pending():
            subagent_status.append(f"{count} finished, resuming…")
        if phase_wait := conv.phase_subagent_wait():
            subagent_status.append(phase_wait)
        return _Inputs(
            reader=reader,
            needs_you=_signal_int(conv, "background_needs_you"),
            hub_key=_hub_key(app),
            background_running=_signal_int(conv, "background_running"),
            subagent_status=tuple(subagent_status),
            dnd=_signal_bool(conv, "background_dnd"),
            context_tokens=_signal_int(conv, "context_tokens"),
            context_window=_signal_int(conv, "context_window"),
            model=short_model(model, ExecutionSettings.provider) if model else "",
            effort=effort_indicator(_signal_text(conv, "effort")),
            plan_usage=_signal_bool(conv, "plan_usage"),
            workers=workers,
            workflow=workflow,
            workflow_stack_label=stack_label,
            staged_authored_sets=_signal_int(conv, "staged_authored_sets"),
            mcp_attention=_signal_int(conv, "mcp_attention"),
            startup=self._startup_text(),
            terminal_count=(
                _signal_int(conv, "terminal_running_count")
                if _signal_bool(conv, "terminal_waiting")
                else 0
            ),
            usage_status=usage_status,
            tokens=(_signal_int(conv, "tokens_in"), _signal_int(conv, "tokens_out")),
            cost=cost_text(
                _signal_float(conv, "cost_usd"), _signal_text(conv, "cost_status", "unavailable")
            ),
            branch=_signal_text(conv, "git_branch"),
            dirty=_signal_bool(conv, "git_dirty"),
            user_line=_signal_text(conv, "statusline_text"),
            theme=current_theme(),
        )

    def _startup_text(self) -> str:
        """Startup work that is not ready yet, without exception details."""
        if self._startup is None:
            return ""
        pending = [report for report in self._startup.snapshot() if report.state.value != "ready"]
        if not pending:
            return ""
        text = ", ".join(f"{report.name} {report.state.value}" for report in pending[:2])
        return text + (f", +{len(pending) - 2} more" if len(pending) > 2 else "")

    def _right(self, reader: bool) -> _Form | None:
        if reader:
            return None
        from agenthicc.tui.keymap import Hint, KeymapError

        try:
            hint = self._state.keymap().hint("composer.shortcuts")
        except (KeymapError, AttributeError, TypeError):
            hint = None
        if isinstance(hint, Hint):
            return _form(f"{escape(hint.keys)} {_tint('muted', escape(hint.label))}")
        return _form(_tint("muted", "/help"))

    # ── the row ───────────────────────────────────────────────────────────────

    def markup(self, cols: int) -> str:
        """The status line as markup, at most *cols* cells wide."""
        reader = _reader(self._state)
        state = self._state_forms(reader)
        parts = _static_parts(self._inputs(reader))
        separator = ", " if reader else f" {_tint('muted', glyphs().sep)} "
        sep_width = _vlen(separator)
        right = self._right(reader)
        lead = "" if reader else " "
        width = max(1, cols - len(lead))
        state_form, chosen, show_right, room = _layout(state, parts, right, sep_width, cols, width)
        pieces = [state[state_form].markup]
        pieces += [parts[i].forms[form].markup for i, form in chosen]
        placed = {i for i, _ in chosen}
        croppable = next(
            (i for i, part in enumerate(parts) if part.croppable and i not in placed), None
        )
        if croppable is not None and room - sep_width >= 8 and cols >= _STATE_ONLY_BELOW:
            pieces.append(_fit(parts[croppable].forms[0].markup, room - sep_width))
            room -= sep_width + min(parts[croppable].forms[0].width, room - sep_width)
        line = lead + separator.join(pieces)
        if show_right and right is not None:
            line += " " * max(2, room + 2) + right.markup
        return _fit(line, cols)

    def sentence(self) -> str:
        """The status as a screen reader hears it: ``Idle. Opus 4.8. Context 12 percent.``"""
        return status_sentence(self._state)


def status_sentence(app_state: AppState) -> str:
    """The state, attention, model and context as sentences (AGX-13 announcer)."""
    from agenthicc.config import ExecutionSettings
    from agenthicc.tui.attention_labels import sessions_need_you

    conv = app_state.conversation
    status = StatusLine(app_state)._state_forms(reader=True)[-1]
    from rich.text import Text

    sentences = [Text.from_markup(status.markup).plain]
    needs = _signal_int(conv, "background_needs_you")
    if needs:
        sentences.append(sessions_need_you(needs).capitalize())
    model = _signal_text(conv, "model_name")
    if model:
        sentences.append(spoken_model(short_model(model, ExecutionSettings.provider)))
    from agenthicc.effort import effort_indicator

    effort = effort_indicator(_signal_text(conv, "effort"))
    if effort:
        sentences.append(f"Effort {effort}")
    if _signal_bool(conv, "plan_usage"):
        sentences.append("Using ChatGPT plan")
    percent = context_percent(
        _signal_int(conv, "context_tokens"), _signal_int(conv, "context_window")
    )
    if percent is not None:
        sentences.append(f"Context {percent} percent")
    return " ".join(f"{sentence}." for sentence in sentences)


# ── the state segment's activity (TUX-10 §2.1) ───────────────────────────────

#: The elapsed time shows after this many seconds, the token count after the second.
_ELAPSED_AFTER_S = 3.0
_TOKENS_AFTER_S = 10.0
#: The target in the state segment: whole, then shortened, then dropped.
_TARGET_CELLS = (48, 28)


def _extras(conv: object, elapsed: str, reader: bool) -> tuple[str, ...]:
    """The muted tail of the state segment: ``12s`` after 3 s, ``↓ 2.1k tokens`` after 10 s."""
    seconds = _cached_elapsed(conv)
    extras: list[str] = []
    if seconds >= _ELAPSED_AFTER_S:
        extras.append(elapsed)
    if not reader and seconds >= _TOKENS_AFTER_S:
        produced = _signal_int(conv, "activity_tokens_out")
        if produced > 0:
            extras.append(f"{glyphs().down} {compact_token_count(produced)} tokens")
    return tuple(extras)


def _waiting_reason(pending: object) -> str:
    """What the open dialog asks of the user: ``approve a command``, ``review the plan``."""
    from agenthicc.tools.approval import ApprovalRequest
    from agenthicc.tui.activity import waiting_reason

    if not isinstance(pending, ApprovalRequest):
        return ""
    return waiting_reason(
        pending.kind, pending.tool_name, workspace_access=bool(pending.workspace_access)
    )


def _working_agents(conv: object) -> int:
    """How many subagent workers are working for this turn (running, queued or asking)."""
    from agenthicc.subagents.pool import SubagentPoolState

    pool = _signal(conv, "subagent_pool_state")
    if not isinstance(pool, SubagentPoolState):
        return 0
    counts = pool_status_counts(pool)
    return counts.running + counts.queued + counts.needs_input


def _tool_activity(conv: object, running: bool) -> tuple[str, str] | None:
    """The verb and target of the newest running tool call, for the state segment.

    ``None`` while only the model is working (the state says ``Thinking``).
    """
    from agenthicc.tui.conversation_store import RunningTool

    calls = _signal(conv, "running_tools")
    if isinstance(calls, tuple) and calls:
        newest = calls[-1]
        if isinstance(newest, RunningTool) and newest.verb:
            return newest.verb, newest.target
    if not running:
        return None
    from agenthicc.tui.activity import tool_verb
    from agenthicc.tui.tool_summary import tool_presentation

    name = _signal_text(conv, "active_tool").strip()
    return (tool_verb(tool_presentation(name)) if name else "Running"), ""


def _activity_words(verb: str, target: str, reader: bool, ellipsis: str) -> tuple[str, ...]:
    """``Reading src/app.py``, shorter forms of it, then the verb alone (a reader hears one)."""
    from agenthicc.tui.activity import activity_text
    from agenthicc.tui.tool_summary import middle_truncate

    if reader:
        return (activity_text(verb, target),)
    is_path = "/" in target and " " not in target
    words = []
    for cells in _TARGET_CELLS:
        if is_path or len(target) <= cells:
            cut = middle_truncate(target, cells, path=is_path, ellipsis=ellipsis)
        else:  # a command reads from its start, cut at the end
            cut = target[: cells - len(ellipsis)].rstrip() + ellipsis
        words.append(activity_text(verb, cut))
    return tuple(dict.fromkeys([*words, verb]))


# ── ComposerComponent ─────────────────────────────────────────────────────────

_HIDDEN_STYLE = Style(dim=True)
#: The block cursor (Claude Code's): reverse video, an attribute, not a colour.
_BLOCK = Style(reverse=True)
#: Added to the ``muted`` token for the empty composer's placeholder (TUX-02).
#: Dim is an attribute, not a colour, so the hint stays visibly secondary even
#: under ``no-color`` while every colour still comes from a theme token (TUX-01).
_DIM = Style(dim=True)


@functools.lru_cache(maxsize=4096)
def _fold(text: str, width: int, single_cells: bool = False) -> tuple[str, ...]:
    """Split *text* into rows of at most *width* cells (at least one row).

    *single_cells* says every character is one cell wide, so rows are slices.
    """
    if not text:
        return ("",)
    if single_cells or text.isascii():
        return tuple(text[start : start + width] for start in range(0, len(text), width))
    rows: list[str] = []
    row: list[str] = []
    used = 0
    for character in text:
        size = cell_len(character)
        if row and used + size > width:
            rows.append("".join(row))
            row, used = [], 0
        row.append(character)
        used += size
    rows.append("".join(row))
    return tuple(rows)


@functools.lru_cache(maxsize=4096)
def _line_rows(text: str, cursor: int | None, width: int) -> tuple[tuple[str, int | None], ...]:
    """Fold one logical line, marking the row and column that hold the cursor.

    The cursor is a block over the character it stands on, as in Claude Code;
    at the end of the line it needs a cell of its own, so a space is added
    there. Only an edited line or the cursor's line misses this cache on a
    keystroke.
    """
    if cursor is None:
        return tuple((row, None) for row in _fold(text, width))
    display = text if cursor < len(text) else text + " "
    rows: list[tuple[str, int | None]] = []
    offset = 0
    single = text.isascii()
    for row in _fold(display, width, single):
        column = cursor - offset if offset <= cursor < offset + len(row) else None
        rows.append((row, column))
        offset += len(row)
    return tuple(rows)


class _Row:
    """One display row of the composer."""

    __slots__ = ("prefix", "text", "cursor", "placeholder")

    def __init__(self, prefix: str, text: str, cursor: int | None, placeholder: str = "") -> None:
        self.prefix = prefix
        self.text = text
        self.cursor = cursor
        self.placeholder = placeholder

    def segments(self) -> Line:
        g = glyphs()
        # The chevron wears the frame's colour, so the composer reads as one panel.
        prefix = Segment(
            self.prefix, style("frame", bold=True) if self.prefix.startswith(g.prompt) else None
        )
        hint = style("muted") + _DIM
        if self.cursor is None:
            tail = (Segment(self.placeholder, hint),) if self.placeholder else ()
            return (prefix, Segment(self.text), *tail)
        c = self.cursor
        if c < len(self.text):
            # Claude Code's block cursor: the character under it in reverse.
            after = self.text[c + 1 :]
            return (
                prefix,
                Segment(self.text[:c]),
                Segment(self.text[c], _BLOCK),
                *((Segment(after),) if after else ()),
            )
        if self.placeholder:
            # An empty prompt: the block sits on the placeholder's first letter.
            return (
                prefix,
                Segment(self.text),
                Segment(self.placeholder[0], style("muted") + _BLOCK),
                Segment(self.placeholder[1:], hint),
            )
        return (prefix, Segment(self.text), Segment(" ", _BLOCK))


def _hidden_row(arrow: str, count: int) -> Line:
    return (Segment(f"  {arrow} {count} more line{'s' if count != 1 else ''}", _HIDDEN_STYLE),)


def _placeholder(width: int, suggestion: str = "") -> str:
    """The longest placeholder form that fits *width* cells, or ``""``.

    The context's *suggestion* (TUX-03) comes first; the shorter generic forms
    are what a narrow frame falls back to.
    """
    forms = (suggestion, *PLACEHOLDER) if suggestion else PLACEHOLDER
    return next((text for text in forms if cell_len(text) <= width), "")


def _suggestion_text(app_state: AppState) -> str:
    """The empty composer's suggestion (``/init``, ``/resume``, attention or a tip)."""
    conv = app_state.conversation
    stored = _signal(conv, "suggestion")
    needs = _signal_int(conv, "background_needs_you")
    if stored is None and needs <= 0:
        return ""
    from agenthicc.tui.suggestions import Suggestion, current_suggestion

    static = stored if isinstance(stored, Suggestion) else None
    suggestion = current_suggestion(static, needs, _hub_key(app_state))
    return suggestion.text if suggestion is not None else ""


class _ComposerView:
    """The composer as a Rich renderable, laid out at the width it is given."""

    def __init__(self, composer: ComposerComponent) -> None:
        self._composer = composer

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> Iterator[Segment]:
        for line in self._composer.lines(options.max_width):
            yield from line
            yield Segment.line()


class ComposerComponent:
    """Renders ``❯ text▌`` from InputState signals.

    Each logical line is folded at the given width (continuation rows are
    indented under the prompt). When the prompt needs more than ``max_rows``
    rows, only the rows around the cursor are drawn, with ``↑ N more lines`` /
    ``↓ N more lines`` in place of the rest (AGX-11). An empty prompt shows a
    muted, dimmed placeholder after the cursor (TUX-02).
    """

    def __init__(self, app_state: AppState, *, max_rows: int = 12) -> None:
        self._state = app_state
        self.max_rows = max(3, max_rows)
        # First visible row while the prompt is taller than max_rows.
        self._top = 0

    def render(self) -> RenderableType:
        return _ComposerView(self)

    def height(self, cols: int) -> int:
        return len(self.lines(cols))

    def _rows(self, cols: int) -> tuple[list[_Row], int]:
        """Return every display row and the index of the row with the cursor."""
        g = glyphs()
        width = max(1, cols - 2)
        inp = self._state.input
        buf = inp.buf()
        cursor = inp.cursor()
        if inp.paste_condensed():
            label = inp.paste_label()
            if not (buf and label and label in "".join(buf)):
                # Callers that set only a paste label show the label.
                buf, cursor = list(label), len(label)
        elif not buf:
            hint = (
                "" if _reader(self._state) else _placeholder(width, _suggestion_text(self._state))
            )
            return [_Row(f"{g.prompt} ", "", 0, hint)], 0
        rows: list[_Row] = []
        cursor_row = 0
        start = 0
        for index, line in enumerate("".join(buf).split("\n")):
            end = start + len(line)
            column = cursor - start if start <= cursor <= end else None
            folded = _line_rows(line, column, width)
            for fold_index, (text, row_cursor) in enumerate(folded):
                if row_cursor is not None:
                    cursor_row = len(rows)
                prefix = f"{g.prompt} " if index == 0 and fold_index == 0 else "  "
                rows.append(_Row(prefix, text, row_cursor))
            start = end + 1
        return rows, cursor_row

    def lines(self, cols: int) -> tuple[Line, ...]:
        """Return the composer's rows as segment lines at *cols* columns."""
        rows, cursor_row = self._rows(cols)
        total = len(rows)
        if total <= self.max_rows:
            self._top = 0
            return tuple(row.segments() for row in rows)
        # Keep the cursor visible, moving the window as little as possible;
        # each hidden side costs one indicator row.
        visible = self.max_rows
        top = self._top
        for _ in range(3):
            top = max(0, min(min(max(top, cursor_row - visible + 1), cursor_row), total - visible))
            visible = self.max_rows - (top > 0) - (top + visible < total)
        top = max(0, min(min(max(top, cursor_row - visible + 1), cursor_row), total - visible))
        self._top = top
        g = glyphs()
        lines: list[Line] = []
        if top > 0:
            lines.append(_hidden_row(g.up, top))
        lines.extend(row.segments() for row in rows[top : top + visible])
        if top + visible < total:
            lines.append(_hidden_row(g.down, total - top - visible))
        return tuple(lines)


# ── ComposerFrame ─────────────────────────────────────────────────────────────


class ComposerFrame:
    """The composer's frame, its title and mode badge, and its hint row (TUX-02)."""

    def __init__(self, app_state: AppState, composer: ComposerComponent) -> None:
        self._state = app_state
        self.composer = composer

    def form(self, cols: int) -> str:
        """``box``, ``rules`` or ``none`` (screen reader) at *cols* columns."""
        ui = _ui(self._state)
        if ui is not None and ui.screen_reader:
            return "none"
        if cols < _RULES_BELOW or (ui is not None and ui.composer_frame == "rules"):
            return "rules"
        return "box"

    def inner_width(self, cols: int) -> int:
        return max(1, cols - 4) if self.form(cols) == "box" else cols

    def height(self, cols: int) -> int:
        borders = 0 if self.form(cols) == "none" else 2
        return borders + self.composer.height(self.inner_width(cols))

    def _title(self) -> str:
        title = _signal_text(self._state.conversation, "session_title")
        return title or UNTITLED

    def _badge(self) -> tuple[str, int]:
        mode = self._state.active_mode()
        name = str(mode.name)
        agent = _signal(self._state, "agent")
        agent_text = (
            f"{escape(agent)} {glyphs().sep} "
            if isinstance(agent, str) and agent not in ("", "default")
            else ""
        )
        markup = agent_text + _tint(_mode_token(name), escape(name), bold=True)
        return markup, _vlen(markup)

    def top(self, cols: int, form: str | None = None) -> str:
        """The top border: a rule ending ``title · Safe ─``, or ``╭─ title ── Safe ─╮``."""
        form = form or self.form(cols)
        if form == "rules":
            return self._rule_top(cols)
        g = glyphs()
        tl, tr, _bl, _br, h, _v = g.box
        left_corner, right_corner = (tl, tr) if form == "box" else (h, h)
        badge, badge_width = self._badge()
        # "╭─ " + title + " " + fill + " " + badge + " ─╮"
        fixed = cell_len(left_corner) + 3 + 1 + badge_width + 2 + cell_len(right_corner)
        room = cols - fixed - 1  # at least one fill cell
        title = self._title()
        if room < cell_len(g.ellipsis) + 1:
            title = ""
        elif cell_len(title) > room:
            title = _cut(title, room - cell_len(g.ellipsis)) + g.ellipsis
        if room + badge_width + 2 < 0:
            badge, badge_width = "", 0
        head = f"{left_corner}{h} "
        title_part = f"{_tint('muted', escape(title))} " if title else ""
        used = cell_len(head) + (cell_len(title) + 1 if title else 0)
        tail_width = (badge_width + 2 if badge else 0) + cell_len(h) + cell_len(right_corner)
        fill = max(0, cols - used - tail_width)
        badge_part = f" {badge} " if badge else ""
        line = (
            _tint("frame", head)
            + title_part
            + _tint("frame", h * fill)
            + badge_part
            + _tint("frame", f"{h}{right_corner}")
        )
        return _fit(line, cols)

    def _rule_top(self, cols: int) -> str:
        """Claude Code's input rule: ``──────── title · Safe ─``, right-aligned."""
        g = glyphs()
        h = g.box[4]
        badge, badge_width = self._badge()
        sep = f" {g.sep} "
        # fill (at least 3) + " " + title + sep + badge + " " + h
        room = cols - 3 - 1 - cell_len(sep) - badge_width - 1 - cell_len(h)
        title = self._title()
        if room < cell_len(g.ellipsis) + 1:
            title = ""
        elif cell_len(title) > room:
            title = _cut(title, room - cell_len(g.ellipsis)) + g.ellipsis
        if title:
            label = f"{_tint('muted', escape(title))}{_tint('muted', sep)}{badge}"
            label_width = cell_len(title) + cell_len(sep) + badge_width
        elif cols - 3 - badge_width - 2 - cell_len(h) >= 0:
            label, label_width = badge, badge_width
        else:
            label, label_width = "", 0
        if not label:
            return _tint("frame", h * cols)
        fill = max(0, cols - label_width - 2 - cell_len(h))
        line = _tint("frame", h * fill) + f" {label} " + _tint("frame", h)
        return _fit(line, cols)

    def bottom(self, cols: int, form: str | None = None) -> str:
        form = form or self.form(cols)
        g = glyphs()
        _tl, _tr, bl, br, h, _v = g.box
        if form == "box":
            return _tint("frame", bl + h * max(0, cols - 2) + br)
        return _tint("frame", h * cols)

    def body(self, cols: int, form: str | None = None) -> list[Line]:
        """The composer rows, inside the box's side borders when boxed."""
        form = form or self.form(cols)
        if form != "box":
            return list(self.composer.lines(cols))
        inner = self.inner_width(cols)
        edge = style("frame")
        v = glyphs().box[5]
        rows: list[Line] = []
        for line in self.composer.lines(inner):
            used = sum(cell_len(segment.text) for segment in line)
            rows.append(
                (
                    Segment(f"{v} ", edge),
                    *line,
                    Segment(" " * max(0, inner - used)),
                    Segment(f" {v}", edge),
                )
            )
        return rows

    def hint_row(self, cols: int) -> str | None:
        """The contextual hints (a turn running, a condensed paste), or ``None`` idle."""
        app = self._state
        conv = app.conversation
        reader = _reader(app)
        if _signal_bool(conv, "terminal_waiting"):
            hints: tuple[tuple[str, str], ...] = (
                ("Esc", "interrupt"),
                ("/ps", "view"),
                ("/stop", "stop all"),
            )
            return _hint_row(hints, cols, reader, current_theme())
        conditions: set[str] = set()
        if _signal_bool(conv, "is_running"):
            conditions.add("running")
        if app.input.paste_condensed() is True:
            conditions.update(("paste", "paste_at_cursor"))
        pool = _signal(conv, "subagent_pool_state")
        if pool is not None:
            conditions.add("subagents")
        if _signal_bool(conv, "backgroundable"):
            conditions.add("backgroundable")
        keymap = app.keymap()
        context = _interrupt_context(app)
        found: list[tuple[str, str]] = []
        for hint in keymap.hints("composer", frozenset(conditions)):
            if not keymap.action(hint.action).when:
                continue
            # Esc and Ctrl+C say what they will do now (UXR-04); a key that does
            # the same as the other is not listed twice.
            if hint.action in ("composer.interrupt", "composer.cancel"):
                label = interrupt_hint(hint.action, context)
                if label is not None:
                    found.append((hint.keys, label))
            else:
                found.append((hint.keys, hint.label))
        if not found:
            return None
        # The row ends with ``? shortcuts`` while the prompt is empty (TUX-10 §2.6).
        tail: tuple[tuple[str, str], ...] = ()
        if not app.input.buf():
            shortcuts = keymap.hint("composer.shortcuts")
            if shortcuts is not None:
                tail = ((shortcuts.keys, shortcuts.label),)
        return _hint_row(tuple(found), cols, reader, current_theme(), tail)


def retry_stop_hint(app: AppState) -> str:
    """``Esc stops``: the key that ends a retrying turn, for the live retry line (UXR-06).

    The key comes from the keymap and what it does from the same table as the hint row
    (:func:`agenthicc.tui.actions.interrupt_hint`), so the two never disagree: in a plain
    turn Esc stops it (a retrying turn has nothing to pause), and in a workflow run it
    pauses the run.
    """
    hint = app.keymap().hint("composer.interrupt")
    label = interrupt_hint("composer.interrupt", _interrupt_context(app))
    if hint is None or label is None:
        return ""
    return f"{hint.keys} {'stops' if label == 'stop' else label}"


def _interrupt_context(app: AppState) -> InterruptContext:
    """What Esc and Ctrl+C would interrupt: a workflow run, subagents, or a plain turn."""
    conv = app.conversation
    progress = _signal(app, "workflow_progress")
    run = _signal(app, "workflow_run")
    workflow = False
    if progress is not None or run is not None:
        # Loaded only once a run exists: the plain first prompt never imports it.
        from agenthicc.workflows.plugin import WorkflowProgress, WorkflowRun

        if isinstance(progress, WorkflowProgress):
            workflow = progress.state == "running"
        else:
            workflow = isinstance(run, WorkflowRun) and run.status == "running"
    return interrupt_context(
        workflow=workflow,
        foreground_agents=bool(_signal(conv, "subagent_foreground")),
        background_agents=_signal_int(conv, "subagent_background_running") > 0,
    )


def _cut(text: str, width: int) -> str:
    out: list[str] = []
    used = 0
    for character in text:
        size = cell_len(character)
        if used + size > width:
            break
        out.append(character)
        used += size
    return "".join(out).rstrip()


# ── rows shared by the workspace ──────────────────────────────────────────────


@functools.lru_cache(maxsize=256)
def _hint_row(
    hints: tuple[tuple[str, str], ...],
    cols: int,
    plain: bool,
    theme: Theme,
    tail: tuple[tuple[str, str], ...] = (),
) -> str:
    """Render ``(keys, label)`` hints in priority order, dropping the last to fit.

    The *tail* hints (``? shortcuts``) always end the row: the others give way first.
    """

    def render(pairs: tuple[tuple[str, str], ...]) -> list[str]:
        return [
            f"[bold]{escape(keys)}[/bold] {_tint('muted', escape(label))}" for keys, label in pairs
        ]

    segs, ends = render(hints), render(tail)
    sep = ", " if plain else f" {_tint('muted', theme.glyphs.sep)} "
    lead = "" if plain else " "
    while len(segs) > 1 and _vlen(lead + sep.join([*segs, *ends])) > cols:
        segs.pop()
    return _fit(lead + sep.join([*segs, *ends]), cols)


def notice_rows(app_state: AppState, cols: int) -> tuple[str, ...]:
    """A notification, the ``/loop`` status or an attention toast, wrapped whole."""
    conv = app_state.conversation
    for name in ("notification", "loop_status", "background_toast"):
        text = _signal(conv, name)
        if isinstance(text, str) and text:
            return _notification_rows(text, cols, current_theme())
    return ()


@functools.lru_cache(maxsize=256)
def _notification_rows(message: str, cols: int, theme: Theme) -> tuple[str, ...]:
    """Return a wrapped notification as muted rows, one per terminal row."""
    return tuple(_tint("muted", escape(row.plain)) for row in _wrap_notification(message, cols))


def _wrap_notification(message: str, cols: int) -> list[Text]:
    """Wrap a notification without discarding any of its text.

    Notifications can contain workflow run IDs, which are long unbroken
    strings; cutting them would make the recovery command unusable. Rich's
    ``Text.wrap(..., overflow="fold")`` keeps every character, wrapping at
    spaces where possible and folding a token wider than the terminal.
    """
    from rich.console import Console
    from rich.text import Text

    width = max(1, cols)
    return list(
        Text(message).wrap(
            Console(width=width, color_system=None, force_terminal=False),
            width=width,
            overflow="fold",
        )
    )
