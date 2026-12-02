"""ConversationStore — reactive single source of truth for the TUI runtime.

This is separate from `agenthicc.conversation_store` (the SQLite-backed
project memory).  This store lives for the application lifetime and drives
the Rich rendering pipeline through Signal subscriptions.

Architecture: PRD-58 §6, PRD-59 §3.
"""

from __future__ import annotations

import math
import os
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from typing import TYPE_CHECKING, Callable, Literal

from agenthicc.reactive import Signal, Computed

if TYPE_CHECKING:
    from agenthicc.runners.workflow_stack import WorkflowFrameSummary
    import asyncio as _asyncio
    from agenthicc.tools.approval import ApprovalRequest
    from agenthicc.tui.retry_episode import RetryCause
    from agenthicc.tui.workspace.notice import Notice, Severity
    from agenthicc.tui.suggestions import Suggestion
    from agenthicc.tui.workspace.streaming import AnswerStream
    from agenthicc.tui.runtime.mode_manager import RuntimeMode
    from agenthicc.workflows.plugin import WorkflowProgress, WorkflowRun
    from agenthicc.subagents.pool import SubagentPoolState


#: How long a transient status-line notice stays (TUX-02, TUX-08).
TRANSIENT_NOTICE_S: float = 4.0

#: How long a stacked notification line stays under the status row.
NOTIFICATION_LINE_S: float = 2.0

#: Notices held behind a dialog; the oldest are dropped past this many.
_HELD_NOTICES_MAX = 8


# ── Agent state ───────────────────────────────────────────────────────────────


class AgentState(Enum):
    IDLE = auto()
    THINKING = auto()
    RUNNING = auto()  # tool executing
    RECOVERING = auto()  # tool failed; LLM deciding how to respond
    COMPLETE = auto()
    ERROR = auto()


# ── Conversation events ───────────────────────────────────────────────────────

EventKind = Literal[
    "turn_start",
    "tool_complete",
    "text",
    "thinking_step",
    "file_modified",
    "error",
    "mention_chips",
    "user_message",
    "tokens",
    # Subagent pool events (PRD-124 Phase 3)
    "subagent_pool_started",
    "subagent_worker_done",
    "subagent_worker_failed",
    "subagent_worker_stop_requested",
    "subagent_transcript_degraded",
    "subagent_pool_done",
    # Cached pool result for resume detection (PRD-124 Phase 4)
    "subagent_pool_result",
    # Generic text line from internal systems (compactor, subagents, etc.)
    "system",
    # One idempotent interrupted tool-exchange recovery projection (PRD-191).
    "tool_recovery",
    # One generation-scoped optional/required MCP startup failure (PRD-191).
    "mcp_server_failure",
    # One transient provider retry (PRD-187). Recorded per try; the transcript
    # folds a run of them into one ``retry_episode`` row (PRD-277).
    "network_retry",
    # Bounded retry for a provider-originated permanent/client error (PRD-198);
    # folded the same way.
    "provider_recovery_retry",
    # Bounded ask_user lifecycle events (PRD-192).
    "question_wait_started",
    "question_answered",
    "question_timed_out",
    "question_cancelled",
    "question_wait_failed",
    # Durable goal-list append/insert projection (PRD-185)
    "goal_list_mutated",
    # Runtime goal_flow phase-plan controls (PRD-194)
    "phase_control_requested",
    "phase_plan_mutated",
    "phase_control_rejected",
    # The session was handed to the background service; it keeps running there.
    "background_handoff",
]


@dataclass
class ConversationEvent:
    event_id: str
    kind: str  # EventKind
    payload: dict[str, object]
    timestamp: float = field(default_factory=time.time)
    rendered: bool = False  # True once ScrollBufferAppender has printed it


@dataclass
class ConversationTurn:
    turn_id: str
    agent_name: str
    timestamp: float = field(default_factory=time.time)
    events: list[ConversationEvent] = field(default_factory=list)
    state: AgentState = AgentState.THINKING


# ── Notification entry ────────────────────────────────────────────────────────


@dataclass
class _NotificationEntry:
    """One stacked transient notification line with its auto-dismiss timer."""

    text: str
    handle: _asyncio.TimerHandle | None = field(default=None)
    #: Drawn for a :meth:`ConversationStore.notify` notice, which screen readers
    #: hear through ``transient_notice`` (so not a second time from the stack).
    announced_as_notice: bool = False


# ── The answer as it is written (UXR-03) ─────────────────────────────────────


@dataclass(frozen=True, slots=True)
class StreamingAnswer:
    """The assistant's text while the model is still writing it (UI state, never persisted).

    ``committed`` counts the characters of the answer already printed to the
    scrollback; ``tail`` is the block still being written, which the live
    region shows above the status line.
    """

    turn_id: str
    committed: int
    tail: str


@dataclass(frozen=True, slots=True)
class StreamCommit:
    """Finished blocks of a streaming answer, to be printed once to the scrollback.

    ``offset`` is the character offset of ``text`` in the answer, so a block is
    printed once whatever else happens. ``markdown`` is what to render: the
    text, after the opening of a code fence or table header that a long block's
    earlier commit left open. ``carry`` is what the text after this commit
    continues in.
    """

    turn_id: str
    offset: int
    text: str
    markdown: str
    carry: str


#: How long after its last change a streaming answer still counts as flowing.
ANSWER_FLOWING_S: float = 2.0


# ── Running tools (operator request) ─────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RunningTool:
    """A tool call or background terminal that is still running.

    The live region draws one row per entry, under the transcript, with a
    blinking ``●`` until the call completes and its permanent row is printed.
    """

    key: str
    """The tool-use id, or ``terminal:<id>`` for a background terminal."""
    operation: str
    target: str
    started_at: float
    background: bool = False
    verb: str = ""
    """What the status line says it is doing (``Reading``, ``Running``); empty for a terminal."""


@dataclass(frozen=True, slots=True)
class CompactionProgress:
    """How far a multi-call compaction has measurably got.

    Only a compaction that summarises its history in several model calls
    (map/reduce) can say so: each finished call is one real step. ``done`` of
    ``total`` counts the calls known so far; ``fraction`` is the furthest the
    bar has reached, so a late extra round of summaries never moves it back.
    A compaction that is one call has no progress to report and none is shown.
    """

    done: int
    total: int
    fraction: float


# ── Queued messages (TUX-04 §2.6) ─────────────────────────────────────────────


@dataclass(frozen=True)
class QueuedMessage:
    """One message typed while a turn runs."""

    id: int
    text: str

    @property
    def joins_turn(self) -> bool:
        """Whether the running turn takes this message at its next tool call.

        An ordinary message does. A command or skill (``/…``, ``$…``) is routed
        locally, so it waits for the end of the turn and runs then.
        """
        text = self.text.strip()
        return bool(text) and not text.startswith(("/", "$"))


class MessageQueue:
    """Messages waiting for the running turn, in order (TUX-04 §2.6).

    The session owns the order (it queues, claims and drains); the composer
    edits and removes entries while the user has focused the queue; the live
    region draws one row per entry from :attr:`items`. ``focus`` is the id of
    the entry the user has selected, or ``None`` while the prompt has focus.
    """

    def __init__(self) -> None:
        self.items: Signal[tuple[QueuedMessage, ...]] = Signal((), name="queued_messages")
        self.focus: Signal[int | None] = Signal(None, name="queue_focus")
        self._next_id = 1

    def _new(self, text: str) -> QueuedMessage:
        message = QueuedMessage(self._next_id, text)
        self._next_id += 1
        return message

    def _set(self, items: tuple[QueuedMessage, ...]) -> None:
        self.items.set(items)
        focus = self.focus()
        if focus is not None and all(item.id != focus for item in items):
            # The focused entry left the queue (claimed, sent or removed):
            # select the first that is left, or give focus back to the prompt.
            self.focus.set(items[0].id if items else None)

    def __len__(self) -> int:
        return len(self.items())

    def __bool__(self) -> bool:
        return bool(self.items())

    def texts(self) -> list[str]:
        return [item.text for item in self.items()]

    def append(self, text: str) -> QueuedMessage:
        message = self._new(text)
        self._set((*self.items(), message))
        return message

    def insert(self, index: int, text: str) -> None:
        """Put *text* back at *index* (a message whose release failed)."""
        items = list(self.items())
        items.insert(index, self._new(text))
        self._set(tuple(items))

    def pop(self, index: int = 0) -> str:
        items = list(self.items())
        message = items.pop(index)
        self._set(tuple(items))
        return message.text

    def remove(self, message_id: int) -> QueuedMessage | None:
        """Remove the entry with *message_id*; return it, or ``None``."""
        items = self.items()
        for item in items:
            if item.id == message_id:
                self._set(tuple(entry for entry in items if entry.id != message_id))
                return item
        return None

    def claim_message(self) -> str | None:
        """Take the first queued message that joins a running turn (not a command)."""
        for item in self.items():
            if item.joins_turn:
                self.remove(item.id)
                return item.text.strip()
        return None

    def clear(self) -> None:
        self._set(())


@dataclass(frozen=True, slots=True)
class RetryNotice:
    """The live state of a retry episode: what failed, which try, the wait (PRD-277).

    One notice lasts from the first failed request until the provider answers
    or the turn ends, and the live region draws it as one line that updates in
    place (:func:`agenthicc.tui.workspace.running_rows.retry_row`).
    """

    cause: RetryCause
    provider: str
    status_code: int | None
    #: The transport retry number; ``0`` while only provider-step retries ran.
    attempt: int
    max_retries: int
    #: Provider-step retries since the last transport retry.
    quick_retries: int
    #: Whole seconds until the next request; ``0`` while one is out.
    seconds_left: int
    #: The wall-clock time the attempt's request was scheduled for; ``0.0``
    #: while only provider-step retries ran. A provider-step retry leaves it.
    next_try_at: float
    #: ``host[:port]`` the failed request went to, and why it never reached it (UXR-06).
    host: str = ""
    network: str = ""
    #: The wait the last retry was scheduled with, in seconds: a long one is no quick retry.
    delay_s: float = 0.0
    #: The wall-clock time the retries stop, ``[execution] transport_retry_max_total_s``
    #: after the episode's first failure; ``0.0`` is no time limit (UXR-06).
    gives_up_at: float = 0.0


# ── Store ─────────────────────────────────────────────────────────────────────


class ConversationStore:
    """Reactive store for the full conversation history and agent state.

    All UI components derive their rendered output from this store's signals.
    No component holds authoritative state of its own.
    """

    def __init__(self) -> None:
        # ── core signals ──────────────────────────────────────────────────────
        self.turns: Signal[list[ConversationTurn]] = Signal([], name="turns")
        self.agent_state: Signal[AgentState] = Signal(AgentState.IDLE, name="agent_state")
        self.active_tool: Signal[str] = Signal("", name="active_tool")
        #: Tool calls of the running turn that have not completed, oldest first.
        self.running_tools: Signal[tuple[RunningTool, ...]] = Signal((), name="running_tools")
        #: Background terminals still running (projected from the terminal manager).
        self.background_tools: Signal[tuple[RunningTool, ...]] = Signal((), name="background_tools")
        self.frame: Signal[int] = Signal(0, name="frame")
        """Shared animation counter for active status surfaces (PRD-120/164).

        ``frame`` advances on active thinking/tool/recovery or compaction ticks.
        It intentionally does not advance while the visible status is idle,
        complete, or in an error state because those renderings are static.
        All animated elements (flower, thinking, compaction spinner) derive
        their frame index from ``frame() % N``. The workspace subscribes once
        for animation redraws.
        """
        self.tokens_in: Signal[int] = Signal(0, name="tokens_in")
        self.tokens_out: Signal[int] = Signal(0, name="tokens_out")
        self.cost_usd: Signal[float] = Signal(0.0, name="cost_usd")
        self.usage_status: Signal[str] = Signal("unavailable", name="usage_status")
        self.cost_status: Signal[str] = Signal("unavailable", name="cost_status")
        self.usage_calls: Signal[int] = Signal(0, name="usage_calls")
        self.session_id: Signal[str] = Signal("", name="session_id")
        self.current_directory: Signal[str] = Signal(os.getcwd(), name="current_directory")
        self.model_name: Signal[str] = Signal("", name="model_name")
        #: The session's resolved reasoning effort in its stored form (PRD-278);
        #: empty when none is set.
        self.effort: Signal[str] = Signal("", name="effort")
        #: Whether the session runs on the ChatGPT plan (PRD-268): the status line then says
        #: "Using ChatGPT plan", as OpenAI's UI guidance asks.
        self.plan_usage: Signal[bool] = Signal(False, name="plan_usage")
        # TUX-02: the composer frame's title and the status line's context meter.
        self.session_title: Signal[str] = Signal("", name="session_title")
        """The session's title: the first prompt, cut as AGX-05 cuts a
        background session's intent; empty until the first prompt."""
        self.suggestion: Signal[Suggestion | None] = Signal(None, name="suggestion")
        """What the empty composer suggests: ``/init``, ``/resume`` or a tip
        (TUX-03). ``None`` until the session has decided; the live
        "N sessions need you" suggestion is not stored here."""
        self.context_tokens: Signal[int] = Signal(0, name="context_tokens")
        """Input tokens (cache reads and writes included) the provider reported
        for the latest main-agent call: how full the context window is."""
        self.context_window: Signal[int] = Signal(0, name="context_window")
        """The model's context window in tokens; 0 when it is not known."""
        # TUX-09: the fullscreen layout and whether its pane is scrolled up.
        self.fullscreen: Signal[bool] = Signal(False, name="fullscreen")
        self.pane_scrolled: Signal[bool] = Signal(False, name="pane_scrolled")
        self.git_branch: Signal[str] = Signal("", name="git_branch")
        """The working directory's branch, ``""`` outside a repository."""
        self.git_dirty: Signal[bool] = Signal(False, name="git_dirty")
        self.mcp_attention: Signal[int] = Signal(0, name="mcp_attention")
        """How many enabled MCP servers are ``failed`` or ``needs_auth`` (MCP-01).

        The status line shows an ``mcp ✗`` badge while it is above zero. The MCP session
        manager owns the count and is the only writer."""
        self.statusline_text: Signal[str] = Signal("", name="statusline_text")
        """The user status-line command's last good output (one sanitized line)."""
        self.notification: Signal[str | None] = Signal(None, name="notification")
        self.transient_notice: Signal[Notice | None] = Signal(None, name="transient_notice")
        """The latest :meth:`notify` notice, for the screen-reader announcer (AGX-13).

        Set by :meth:`notify` and cleared after :data:`TRANSIENT_NOTICE_S`. The
        sighted display of the same notice is a stacked ``notification`` line.
        """
        self._transient_notice_handle: _asyncio.TimerHandle | None = None
        self._dialog_open = False
        """A dialog (approval, question or overlay) owns the screen (UXR-02 FR-5)."""
        self._held_notices: list[tuple[str, float]] = []
        """Lines of notices raised while a dialog was open, drawn when it closes."""
        self.loop_status: Signal[str | None] = Signal(None, name="loop_status")
        """Persistent footer projection for an active session ``/loop``."""
        self.workflow_stack: Signal[tuple[WorkflowFrameSummary, ...]] = Signal(
            (), name="workflow_stack"
        )
        self.staged_authored_sets: Signal[int] = Signal(0, name="staged_authored_sets")
        """Immutable summaries of the foreground workflow frames."""
        self.transcript_loading: Signal[bool] = Signal(False, name="transcript_loading")
        """True while a resumed session transcript is being replayed."""
        self.compaction_active: Signal[bool] = Signal(False, name="compaction_active")
        """True while a compaction LLM call is in flight (PRD-119)."""
        self.handoff_pending: Signal[bool] = Signal(False, name="handoff_pending")
        """``/background`` waits for the running tool call to end before handing over."""
        self.compaction_progress: Signal[CompactionProgress | None] = Signal(
            None, name="compaction_progress"
        )
        """Measured progress of the running compaction, ``None`` when it has none."""
        self.compaction_seconds: Signal[int] = Signal(0, name="compaction_seconds")
        """Whole seconds the running compaction has taken: redraws its row once a second,
        which keeps the elapsed time moving under ``reduced_motion`` too."""
        self._compaction_started_at: float | None = None
        self.subagent_pool_state: Signal[SubagentPoolState | None] = Signal(
            None, name="subagent_pool_state"
        )
        """The latest subagent pool snapshot; ``None`` once nothing is left to show.

        A finished pool stays while the panel still lists rows (AGX-08 §5.1);
        :meth:`tick` clears it after that.
        """
        self.subagent_rows: Signal[int] = Signal(0, name="subagent_rows")
        """How many worker rows the subagent panel lists now (finished rows expire)."""
        self.subagent_foreground: Signal[frozenset[str]] = Signal(
            frozenset(), name="subagent_foreground"
        )
        self.subagent_background_running: Signal[int] = Signal(
            0, name="subagent_background_running"
        )
        self.subagent_finished_pending: Signal[int] = Signal(0, name="subagent_finished_pending")
        self.subagent_wake_paused: Signal[bool] = Signal(False, name="subagent_wake_paused")
        self.phase_subagent_wait: Signal[str] = Signal("", name="phase_subagent_wait")
        self.subagent_last_activity: dict[str, float] = {}
        self.subagent_activity_ages: Signal[tuple[tuple[str, int], ...]] = Signal(
            (), name="subagent_activity_ages"
        )
        # PRD-149: owned background-terminal wait projection.  These are
        # separate signals so a live wait can refresh its elapsed/count line
        # without changing the conversation event stream.
        self.terminal_waiting: Signal[bool] = Signal(False, name="terminal_waiting")
        self.terminal_wait_id: Signal[str] = Signal("", name="terminal_wait_id")
        self.terminal_wait_label: Signal[str] = Signal("", name="terminal_wait_label")
        self.terminal_wait_elapsed_s: Signal[float] = Signal(0.0, name="terminal_wait_elapsed_s")
        self.terminal_running_count: Signal[int] = Signal(0, name="terminal_running_count")
        self.foreground_commands: Signal[frozenset[str]] = Signal(
            frozenset(), name="foreground_commands"
        )
        """Handles of the commands a running tool call waits on, which Ctrl+B can move."""
        # AGX-10: cross-session attention is presentation state, not kernel state.
        self.background_needs_you: Signal[int] = Signal(0, name="background_needs_you")
        self.background_running: Signal[int] = Signal(0, name="background_running")
        self.background_dnd: Signal[bool] = Signal(False, name="background_dnd")
        self.background_toast: Signal[str | None] = Signal(None, name="background_toast")
        self.background_toast_kind: Signal[Literal["needs", "finished", "failed"] | None] = Signal(
            None, name="background_toast_kind"
        )
        self.terminal_focused: Signal[bool] = Signal(True, name="terminal_focused")
        self.terminal_focus_known: Signal[bool] = Signal(False, name="terminal_focus_known")
        """True once the terminal has reported a focus change (TUX-10 §2.3): until then
        ``terminal_focused`` is only the starting guess."""
        self.retry: Signal[RetryNotice | None] = Signal(None, name="retry")
        """The retry episode that is running, or ``None`` (PRD-277)."""
        self._retry_deadline: float | None = None
        self.agents_target: Signal[str | None] = Signal(None, name="agents_target")
        self.agents_item_target: Signal[str | None] = Signal(None, name="agents_item_target")
        self.agents_toast_target: Signal[str | None] = Signal(None, name="agents_toast_target")
        #: Messages typed during a turn, shown above the composer (TUX-04 §2.6).
        self.queue = MessageQueue()
        # Internal: per-line notification stack.
        # notify_transient() appends; each dismiss closure removes only its own
        # entry by identity, leaving other lines untouched.
        self._notification_lines: list[_NotificationEntry] = []
        # True while _sync_notification_signal() is writing to self.notification.
        # Prevents the notification.subscribe callback from treating our own
        # write as an "external clear".
        self._notification_syncing: bool = False
        # Counts consecutive tool_complete events in the current group.
        # Resets to 0 when a text event or turn_start arrives.
        # Drives the collapsed "…and N more" summary in the scroll buffer.
        self.tool_group_count: Signal[int] = Signal(0, name="tool_group_count")
        # Number of tool calls currently hidden above the scroll-buffer threshold.
        # Set live by ScrollBufferAppender as each overflow call arrives;
        # reset to 0 when the group closes (text/error event).
        # The workspace renders this as a live "└ …and N more" bridge row.
        self.live_tool_overflow: Signal[int] = Signal(0, name="live_tool_overflow")

        self.streaming_text: Signal[StreamingAnswer | None] = Signal(None, name="streaming_text")
        """The answer being written, or ``None`` (UXR-03). UI state: never persisted."""
        self.answer_flowing: Signal[bool] = Signal(False, name="answer_flowing")
        """Text arrived in the last :data:`ANSWER_FLOWING_S` seconds: the status line says ``Writing``."""

        # ── computed values ───────────────────────────────────────────────────
        self.is_running: Computed[bool] = Computed(
            lambda: (
                self.agent_state() not in (AgentState.IDLE, AgentState.COMPLETE, AgentState.ERROR)
            ),
            self.agent_state,
            name="is_running",
        )
        self.turn_count: Computed[int] = Computed(
            lambda: len(self.turns()),
            self.turns,
            name="turn_count",
        )
        self.total_tokens: Computed[int] = Computed(
            lambda: self.tokens_in() + self.tokens_out(),
            self.tokens_in,
            self.tokens_out,
            name="total_tokens",
        )

        # ── animation (driven by tick) ────────────────────────────────────────
        self._start_time: float = 0.0
        # ``elapsed_s`` is intentionally wall-clock based for turn telemetry.
        # The status bar uses this separate cached clock so a render caused by
        # SIGWINCH cannot change a waiting modal's visible duration.
        self.display_elapsed_s: Signal[float] = Signal(0.0, name="display_elapsed_s")
        self._display_paused: bool = False
        self._last_display_tick: float | None = None
        # The outer activity spans all LLM turns belonging to one user request
        # (for example, every phase of a workflow).  ``begin_turn``/
        # ``close_turn`` still delimit individual ConversationTurn records,
        # but the status bar must not reset while that outer activity remains
        # live.  This is deliberately wall-clock based: the value represents
        # the total time between the activity becoming non-idle and returning
        # to IDLE, including internal turn boundaries and user-owned waits.
        self.activity_elapsed_s: Signal[float] = Signal(0.0, name="activity_elapsed_s")
        self._activity_start_time: float = 0.0
        self._activity_tokens_out_base: int = 0
        self._activity_active: bool = False
        self._activity_external_scope: bool = False
        #: A workflow run stopped inside this activity (UXR-04): its closing row
        #: reads ``Stopped after`` and never ``Done in``.
        self._activity_stopped: bool = False

        # ── internal ──────────────────────────────────────────────────────────
        self._current_turn: ConversationTurn | None = None
        self._event_subscribers: list[Callable[[ConversationEvent], None]] = []
        # Event IDs are the projection idempotency boundary. Historical
        # events are seeded during transcript replay so a later recovery
        # signal cannot append the same notice a second time.
        self._events_by_id: dict[str, ConversationEvent] = {}
        self._commit_subscribers: list[Callable[[StreamCommit], None]] = []
        self._answer_stream: AnswerStream | None = None
        self._answer_changed_at: float = 0.0
        # Subscribe to detect external notification.set(None) and cancel stacked timers.
        self.notification.subscribe(self._on_notification_externally_cleared)

    # ── tick ──────────────────────────────────────────────────────────────────

    @property
    def elapsed_s(self) -> float:
        """Wall-clock seconds since the current turn started, or 0.0 when idle.

        This remains the source for turn-completion telemetry.  The status bar
        uses :attr:`activity_elapsed_s` for the total outer activity duration;
        :attr:`display_elapsed_s` remains the cached per-turn active-work
        duration used by waiting-modal behavior.
        """
        return time.monotonic() - self._start_time if self._start_time else 0.0

    def _advance_display_clock(self, now: float) -> None:
        """Accumulate active-work time without reading the clock from render.

        ``_last_display_tick`` is moved while paused as well.  That prevents
        the entire user-wait interval from being charged when the next active
        tick arrives.
        """
        previous = self._last_display_tick
        self._last_display_tick = now
        if previous is None or self._display_paused or self._current_turn is None:
            return
        delta = max(0.0, now - previous)
        if delta:
            self.display_elapsed_s.set(self.display_elapsed_s() + delta)

    def _advance_activity_clock(self, now: float) -> None:
        """Refresh the visible total wall-clock duration of outer activity.

        Prompt waits deliberately do not call this helper from the periodic
        tick.  The start timestamp remains authoritative, so callers such as
        ``end_activity`` can still capture the complete wall-clock duration
        once without publishing a visually unchanged value every 50 ms.
        """

        if not self._activity_active:
            return
        elapsed = max(0.0, now - self._activity_start_time)
        if elapsed != self.activity_elapsed_s():
            self.activity_elapsed_s.set(elapsed)

    def begin_activity(self) -> None:
        """Start the total-duration clock for one user-level agent activity.

        The operation is idempotent so the TUI can establish the outer scope
        before dispatching a direct turn or a multi-phase workflow. Individual
        ``begin_turn`` calls nested inside that scope do not reset this clock.
        """

        if self._activity_active:
            # An outer caller may claim an activity after a direct turn has
            # already opened its implicit scope. Preserve the single clock but
            # transfer the final IDLE boundary to that outer caller.
            self._activity_external_scope = True
            return
        self._start_activity(external=True)

    def _start_activity(self, *, external: bool) -> None:
        """Start an activity clock, recording who owns its idle boundary."""

        if self._activity_active:
            return
        self._activity_active = True
        self._activity_external_scope = external
        self._activity_start_time = time.monotonic()
        self._activity_tokens_out_base = self.tokens_out()
        self.activity_elapsed_s.set(0.0)

    def activity_tokens_out(self) -> int:
        """Output tokens the provider has reported since this activity began (TUX-10)."""
        return max(0, self.tokens_out() - self._activity_tokens_out_base)

    @property
    def is_activity_active(self) -> bool:
        """Whether the outer user-level activity is between its idle edges."""

        return self._activity_active

    def mark_activity_stopped(self) -> None:
        """Record that a workflow run stopped inside the current activity.

        The activity's closing row then says ``Stopped after`` instead of
        ``Done in``. Nothing is recorded outside an activity.
        """
        if self._activity_active:
            self._activity_stopped = True

    def end_activity(self) -> float:
        """Stop and reset the outer activity clock, returning its total seconds."""

        if not self._activity_active:
            return 0.0
        self._advance_activity_clock(time.monotonic())
        elapsed = self.activity_elapsed_s()
        # Publish the final wall-clock value before resetting the reactive
        # clock.  The scroll renderer reports the complete activity duration
        # after the final per-turn duration row.
        self.agent_state.set(AgentState.IDLE)
        closing: dict[str, object] = {"elapsed_s": elapsed}
        if self._activity_stopped:
            closing["stopped"] = True
        self.append_event("activity_complete", closing)
        self._activity_active = False
        self._activity_external_scope = False
        self._activity_stopped = False
        self._activity_start_time = 0.0
        self.activity_elapsed_s.set(0.0)
        return elapsed

    def set_display_paused(self, paused: bool) -> None:
        """Pause or resume the cached UI clock at an idempotent state edge.

        ``AppState.pending_approval`` calls this synchronously, so repeated
        signal writes and overlay replacements cannot double-count a wait.
        """
        if paused == self._display_paused:
            return
        now = time.monotonic()
        # Capture active work up to the exact pause edge.  When resuming, the
        # current paused timestamp becomes the new accumulation baseline.
        self._advance_display_clock(now)
        self._display_paused = paused
        self._last_display_tick = now
        if not paused:
            # Publish one current outer-activity value at the response
            # boundary so the first non-waiting render is not stale. The
            # workspace coalesces this with the pending-state redraw.
            self._advance_activity_clock(now)

    def tick(self, *, paused: bool | None = None) -> None:
        """Advance active animation and cached active-work time.

        The session pauses this tick while an approval or question overlay is
        waiting for the user. That keeps the status bar and Live region stable
        while a modal prompt owns the terminal. ``paused=None`` uses the
        authoritative state set by ``AppState.pending_approval``; an explicit
        boolean is retained for session-loop callers and focused tests.
        """
        if paused is not None:
            self.set_display_paused(paused)
        now = time.monotonic()
        self._advance_display_clock(now)
        self._advance_retry(now)
        self.age_answer(now)
        if self.subagent_last_activity or self.subagent_activity_ages():
            wall = time.time()
            self.subagent_activity_ages.set(
                tuple(
                    (pool_id, int(max(0, wall - at)))
                    for pool_id, at in self.subagent_last_activity.items()
                )
            )
        pool = self.subagent_pool_state()
        if pool is not None:
            wall = time.time()
            if pool.expired(wall):
                self.subagent_pool_state.set(None)
                self.subagent_rows.set(0)
            else:
                self.subagent_rows.set(len(pool.shown(wall)))
        if self._display_paused:
            return
        # The activity start timestamp remains live while a prompt owns the
        # terminal, but publishing its changing wall-clock value would redraw
        # the same frozen waiting modal on every session tick. Capture the
        # elapsed value again when the wait ends or the activity completes.
        self._advance_activity_clock(now)
        if self.compaction_active():
            self.compaction_seconds.set(int(self.compaction_elapsed(now)))
        # Idle/complete/error status is static. Publishing a frame on every
        # idle tick would cause Workspace to refresh the Live block at 20 Hz;
        # terminals or captured clients that do not interpret Rich's erase
        # controls would then display duplicate idle panels (PRD-164).
        if (
            self.is_running()
            or self.compaction_active()
            or self.running_tools()
            or self.background_tools()
            or self.handoff_pending()
        ):
            # Running-tool rows blink their dot, so they keep the clock going.
            self.frame.set(self.frame() + 1)

    def begin_compaction(self) -> None:
        """Start the inline compaction row and its clock."""
        self._compaction_started_at = time.monotonic()
        self.compaction_progress.set(None)
        self.compaction_seconds.set(0)
        self.compaction_active.set(True)

    def end_compaction(self) -> None:
        """Take the compaction row down.

        The start time stays until the next :meth:`begin_compaction`, so the
        result row can still say how long the whole attempt took, including a
        local fallback that runs after the summary call has returned.
        """
        self.compaction_active.set(False)
        self.compaction_progress.set(None)

    def compaction_elapsed(self, now: float | None = None) -> float:
        """Seconds since :meth:`begin_compaction`; ``0.0`` when none has begun."""
        started = self._compaction_started_at
        if started is None:
            return 0.0
        return max(0.0, (time.monotonic() if now is None else now) - started)

    def report_compaction_progress(self, done: int, total: int) -> None:
        """Record that *done* of the *total* calls known so far have finished."""
        if total <= 0:
            return
        previous = self.compaction_progress()
        fraction = min(1.0, max(0, done) / total)
        if previous is not None:
            fraction = max(fraction, previous.fraction)
        self.compaction_progress.set(CompactionProgress(done, total, fraction))

    def set_terminal_wait(
        self,
        *,
        terminal_id: str,
        label: str,
        elapsed_s: float,
        running_count: int,
    ) -> None:
        """Project one active terminal wait into the reactive status bar."""

        self.terminal_waiting.set(True)
        self.terminal_wait_id.set(terminal_id)
        self.terminal_wait_label.set(label)
        self.terminal_wait_elapsed_s.set(max(0.0, elapsed_s))
        self.terminal_running_count.set(max(0, running_count))

    def backgroundable(self) -> bool:
        """Whether Ctrl+B has foreground work to move: a command or a subagent pool."""
        return bool(self.foreground_commands() or self.subagent_foreground())

    def clear_terminal_wait(self) -> None:
        """Clear terminal wait state after completion, cancellation, or close."""

        self.terminal_waiting.set(False)
        self.terminal_wait_id.set("")
        self.terminal_wait_label.set("")
        self.terminal_wait_elapsed_s.set(0.0)
        self.terminal_running_count.set(0)

    def begin_retry(
        self,
        attempt: int,
        max_retries: int,
        delay_s: float,
        *,
        cause: RetryCause,
        provider: str = "",
        status_code: int | None = None,
        host: str = "",
        network: str = "",
        gives_up_at: float = 0.0,
    ) -> None:
        """A transport retry was scheduled: start or update the live retry line (PRD-277)."""
        self._schedule_retry(
            RetryNotice(
                cause=cause,
                provider=provider,
                status_code=status_code,
                attempt=attempt,
                max_retries=max_retries,
                quick_retries=0,
                seconds_left=0,
                next_try_at=time.time() + max(0.0, delay_s),
                host=host,
                network=network,
                delay_s=max(0.0, delay_s),
                gives_up_at=gives_up_at,
            ),
            delay_s,
        )

    def begin_step_retry(
        self,
        delay_s: float,
        *,
        attempt: int,
        max_retries: int,
        cause: RetryCause,
        provider: str = "",
        status_code: int | None = None,
        host: str = "",
        network: str = "",
        gives_up_at: float = 0.0,
    ) -> None:
        """A provider-step retry was scheduled: count it on the live retry line.

        It is a retry inside try number *attempt*, so the line takes that number and the
        failure's own cause (UXR-06). When the step loop could not say why the request failed
        (*cause* is ``UNKNOWN``), a running episode keeps the cause it had.
        """
        from agenthicc.tui.retry_episode import RetryCause

        current = self.retry()
        if current is None:
            current = RetryNotice(
                cause=cause,
                provider=provider,
                status_code=status_code,
                attempt=attempt,
                max_retries=max_retries,
                quick_retries=0,
                seconds_left=0,
                next_try_at=0.0,
            )
        known = cause is not RetryCause.UNKNOWN
        self._schedule_retry(
            replace(
                current,
                cause=cause if known else current.cause,
                provider=provider or current.provider,
                status_code=status_code if known else current.status_code,
                host=host if known else current.host,
                network=network if known else current.network,
                attempt=attempt,
                max_retries=max_retries,
                quick_retries=current.quick_retries + 1,
                delay_s=max(0.0, delay_s),
                gives_up_at=gives_up_at,
            ),
            delay_s,
        )

    def end_retry(self) -> None:
        """The provider answered, or the turn ended: take the live retry line down."""
        self._retry_deadline = None
        self.retry.set(None)

    def _schedule_retry(self, notice: RetryNotice, delay_s: float) -> None:
        wait = max(0.0, delay_s)
        self._retry_deadline = time.monotonic() + wait
        self.retry.set(replace(notice, seconds_left=math.ceil(wait)))

    def _advance_retry(self, now: float) -> None:
        """Publish the seconds left before the next request; ``0`` once it is out."""
        deadline = self._retry_deadline
        current = self.retry()
        if deadline is None or current is None:
            return
        left = max(0, math.ceil(deadline - now))
        if left == 0:
            self._retry_deadline = None
        if current.seconds_left != left:
            self.retry.set(replace(current, seconds_left=left))

    # ── turn lifecycle ────────────────────────────────────────────────────────

    def notify(
        self,
        severity: Severity,
        text: str,
        *,
        duration: float | None = None,
    ) -> Notice:
        """Tell the operator *text* for a few seconds (TUX-08, UXR-02).

        The notice is drawn as one stacked ``notification`` line under the
        status row, exactly like a :meth:`notify_transient` line (its glyph says
        the severity, and it leaves after *duration*, :data:`NOTIFICATION_LINE_S`
        by default); it is set on ``transient_notice`` for the screen-reader
        announcer, which speaks it once; and it is written to the session's
        diagnostics log, so ``/logs`` shows what flashed past.

        While a dialog owns the screen (:meth:`set_dialog_open`) a notice is held
        and drawn when the dialog closes; an ``error`` is always drawn at once.
        With no running event loop (headless, tests) a line stays until cleared.
        """
        import asyncio

        from agenthicc.tui.workspace.notice import Notice

        notice = Notice(severity, text)
        if self._transient_notice_handle is not None:
            self._transient_notice_handle.cancel()
            self._transient_notice_handle = None
        self.transient_notice.set(notice)

        def _clear() -> None:
            self._transient_notice_handle = None
            if self.transient_notice() is notice:
                self.transient_notice.set(None)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            self._transient_notice_handle = loop.call_later(
                TRANSIENT_NOTICE_S if duration is None else duration, _clear
            )

        self._log_notice(severity, text)
        line_s = NOTIFICATION_LINE_S if duration is None else duration
        if self._dialog_open and severity != "error":
            self._held_notices = [*self._held_notices, (notice.plain(), line_s)][
                -_HELD_NOTICES_MAX:
            ]
        else:
            self._push_line(notice.plain(), line_s, announced_as_notice=True)
        return notice

    @staticmethod
    def _log_notice(severity: Severity, text: str) -> None:
        """Write a notice to the diagnostics log, when the session has one."""
        from agenthicc.tui.diagnostics import stderr_sink

        sink = stderr_sink()
        if sink is not None:
            sink.record(severity, text)

    def set_dialog_open(self, is_open: bool) -> None:
        """Say whether a dialog owns the screen; closing it draws the held notices."""
        if is_open == self._dialog_open:
            return
        self._dialog_open = is_open
        if is_open:
            return
        held, self._held_notices = self._held_notices, []
        for line, line_s in held:
            self._push_line(line, line_s, announced_as_notice=True)

    def notification_to_announce(self) -> str:
        """The ``notification`` text without the lines a :meth:`notify` notice drew.

        The announcer speaks those through ``transient_notice``, with the severity
        as a word, so the stack must not say them again.
        """
        rest = self.notification() or ""
        for entry in self._notification_lines:
            if entry.announced_as_notice:
                rest = rest.replace(entry.text, "", 1)
        return "\n".join(part for part in rest.split("\n") if part.strip())

    def notify_transient(self, message: str, duration: float = NOTIFICATION_LINE_S) -> None:
        """Append a transient notification line that auto-dismisses after *duration* seconds.

        Multiple calls while notifications are still visible stack vertically —
        each new message appears on its own line below any existing ones.  Each
        line carries its own independent timer and is removed when its timer
        fires, leaving the other lines untouched.

        A direct ``notification.set(None)`` call from anywhere cancels all
        stacked lines and their timers immediately (via the subscription set up
        in ``__init__``).

        Safe to call with no running event loop (headless / tests): the message
        is set persistently with no dismiss scheduled.
        """
        self._push_line(message, duration)

    def _push_line(self, text: str, duration: float, *, announced_as_notice: bool = False) -> None:
        """Stack *text* under the status row until its own timer removes it."""
        import asyncio

        entry = _NotificationEntry(text=text, announced_as_notice=announced_as_notice)

        def _dismiss() -> None:
            # Remove only this entry by identity; leave other lines alone.
            self._notification_lines = [e for e in self._notification_lines if e is not entry]
            self._sync_notification_signal()

        self._notification_lines.append(entry)
        self._sync_notification_signal()

        try:
            loop = asyncio.get_running_loop()
            entry.handle = loop.call_later(duration, _dismiss)
        except RuntimeError:
            pass  # no running event loop — stays persistent (tests/headless)

    def _sync_notification_signal(self) -> None:
        """Recompute the notification signal from the current line stack."""
        lines = [e.text for e in self._notification_lines]
        self._notification_syncing = True
        try:
            self.notification.set("\n".join(lines) if lines else None)
        finally:
            self._notification_syncing = False

    def _on_notification_externally_cleared(self) -> None:
        """Cancel all stacked transient lines when notification is set to None externally."""
        if self._notification_syncing:
            return  # our own write — ignore
        if self.notification() is not None:
            return  # only care about set(None)
        # Cancel all pending dismiss timers and drop the stack.
        for entry in self._notification_lines:
            if entry.handle is not None:
                try:
                    entry.handle.cancel()
                except Exception:  # noqa: BLE001
                    pass
        self._notification_lines.clear()

    def begin_turn(self, agent_name: str, turn_id: str | None = None) -> ConversationTurn:
        tid = turn_id or str(uuid.uuid4())
        # Direct callers that do not have an outer TUI activity still get a
        # correctly scoped total clock. TUISession starts the outer scope first
        # for workflows so consecutive internal turns share one duration.
        if not self._activity_active:
            self._start_activity(external=False)
        turn = ConversationTurn(turn_id=tid, agent_name=agent_name)
        self._current_turn = turn
        self.turns.set(self.turns.get() + [turn])
        self._start_time = time.monotonic()
        self.display_elapsed_s.set(0.0)
        self._display_paused = False
        self._last_display_tick = self._start_time
        self.agent_state.set(AgentState.THINKING)
        return turn

    @property
    def is_turn_active(self) -> bool:
        """True when a turn is currently open (between begin_turn and close_turn)."""
        return self._current_turn is not None

    def close_turn(self, *, error: str | None = None, interrupted: bool = False) -> None:
        """Idempotent cleanup for one ConversationTurn.

        Safe to call multiple times; subsequent calls are no-ops.

        When an outer activity is active, this closes only the individual
        ConversationTurn and leaves the store non-idle. The outer
        ``end_activity()`` call owns the final transition to IDLE.

        Parameters
        ----------
        error:
            Human-readable error string including the exception class name
            (``"ReadTimeout: ..."``) or ``None`` for a clean exit.
            When set, appends an ``error`` scroll-buffer event and marks the
            turn as ``AgentState.ERROR`` internally. An outer activity remains
            non-idle until its own ``end_activity()`` call.
        interrupted:
            The user stopped the turn (Esc or Ctrl+C). The ``turn_complete``
            event says so, and the transcript ends the turn with
            ``Interrupted after …`` (TUX-10 §2.2).
        """
        # Capture elapsed before clearing _start_time.
        elapsed = self.elapsed_s
        if self._current_turn is not None:
            if error:
                self._current_turn.state = AgentState.ERROR
                self.append_event("error", {"message": error})
            else:
                self._current_turn.state = AgentState.COMPLETE
            # Always emit turn_complete (with elapsed) so the scroll buffer can
            # print the turn duration regardless of success or error path.
            from agenthicc.tui.turn_summary import summarize_turn

            ending: dict[str, object] = {
                "elapsed_s": elapsed,
                **summarize_turn(self._current_turn.events),
            }
            if interrupted:
                ending["interrupted"] = True
            self.append_event("turn_complete", ending)
        self.end_answer()
        activity_active = self._activity_active
        external_activity = self._activity_external_scope
        self._current_turn = None
        # An outer TUI activity owns the real IDLE boundary. Between workflow
        # phases, remain non-idle so the status duration continues accumulating;
        # end_activity() performs the final transition to IDLE.
        if external_activity:
            self.agent_state.set(AgentState.THINKING)
        else:
            self.agent_state.set(AgentState.IDLE)
        self.active_tool.set("")
        self.running_tools.set(())
        self.end_retry()
        self._start_time = 0.0
        self.display_elapsed_s.set(0.0)
        self._display_paused = False
        self._last_display_tick = None
        if activity_active and not external_activity:
            self.end_activity()

    def end_turn(self) -> None:
        """Close the turn successfully. Prefer ``close_turn()`` for new code."""
        self.close_turn()

    def fail_turn(self, error: str) -> None:
        """Close the turn with an error. Prefer ``close_turn(error=...)`` for new code."""
        self.close_turn(error=error)

    # ── the answer as it is written (UXR-03) ──────────────────────────────────

    def stream_answer(self, turn_id: str, delta: str, *, paragraphs_only: bool = False) -> None:
        """Take one text delta of the answer being written.

        This is the one way a delta reaches the UI. The stream behind it commits
        finished blocks (:meth:`on_stream_commit`) and publishes the block in
        progress (:attr:`streaming_text`), at most 20 times a second. With
        *paragraphs_only* it commits whole paragraphs and publishes no tail.
        """
        stream = self._answer_stream
        if stream is None:
            # Imported on the first delta: it is not on the first-prompt path.
            from agenthicc.tui.workspace.streaming import AnswerStream

            stream = self._answer_stream = AnswerStream(
                self, turn_id, paragraphs_only=paragraphs_only
            )
        stream.push(delta)

    def end_answer(self) -> None:
        """The answer ended, was interrupted or failed: stop publishing and clear the tail."""
        stream, self._answer_stream = self._answer_stream, None
        if stream is not None:
            stream.close()
        self.streaming_text.set(None)
        self.answer_flowing.set(False)

    def publish_answer(self, answer: StreamingAnswer, now: float) -> None:
        """Publish the answer's tail (called by the stream); *now* is its monotonic time."""
        self._answer_changed_at = now
        self.streaming_text.set(answer)
        self.answer_flowing.set(True)

    def age_answer(self, now: float) -> None:
        """Say ``Thinking`` again once no text has arrived for :data:`ANSWER_FLOWING_S`."""
        if self.answer_flowing() and now - self._answer_changed_at > ANSWER_FLOWING_S:
            self.answer_flowing.set(False)

    def on_stream_commit(self, fn: Callable[[StreamCommit], None]) -> Callable[[], None]:
        """Subscribe to the blocks a streaming answer commits. Returns unsubscribe callable."""
        self._commit_subscribers.append(fn)

        def unsubscribe() -> None:
            try:
                self._commit_subscribers.remove(fn)
            except ValueError:
                pass

        return unsubscribe

    def emit_stream_commit(self, commit: StreamCommit) -> None:
        """Hand finished blocks to the scrollback (called by the stream)."""
        for sub in list(self._commit_subscribers):
            try:
                sub(commit)
            except Exception:  # noqa: BLE001
                pass

    # ── tool state ────────────────────────────────────────────────────────────

    def set_tool(self, name: str) -> None:
        self.active_tool.set(name)
        self.agent_state.set(AgentState.RUNNING)

    def start_running_tool(self, tool: RunningTool) -> None:
        """Show *tool* as running until :meth:`finish_running_tool` (by its key)."""
        others = tuple(item for item in self.running_tools() if item.key != tool.key)
        self.running_tools.set((*others, tool))

    def finish_running_tool(self, key: str) -> None:
        current = self.running_tools()
        remaining = tuple(item for item in current if item.key != key)
        if len(remaining) != len(current):
            self.running_tools.set(remaining)

    def clear_tool(self, success: bool = True) -> None:
        self.active_tool.set("")
        if self.agent_state() == AgentState.RUNNING:
            next_state = AgentState.THINKING if success else AgentState.RECOVERING
            self.agent_state.set(next_state)

    # ── metrics ───────────────────────────────────────────────────────────────

    def add_tokens(self, inp: int, out: int, cost: float) -> None:
        if inp > 0:
            # One call's input is the context it sent (TUX-02 context meter).
            self.context_tokens.set(inp)
        self.tokens_in.set(self.tokens_in() + inp)
        self.tokens_out.set(self.tokens_out() + out)
        self.cost_usd.set(self.cost_usd() + cost)
        self.usage_status.set("complete")
        self.cost_status.set("estimated")
        self.usage_calls.set(self.usage_calls() + 1)

    def set_tokens(self, inp: int, out: int, cost: float) -> None:
        """Overwrite token counts with authoritative absolute values.

        Used by the AgentRunComplete reconciliation path.  Signal equality
        short-circuits no-ops, so calling this with already-correct values
        causes zero extra redraws.
        """
        self.tokens_in.set(inp)
        self.tokens_out.set(out)
        self.cost_usd.set(cost)
        self.usage_status.set("complete")
        self.cost_status.set("estimated")

    # ── event appending ───────────────────────────────────────────────────────

    def append_event(
        self,
        kind: str,
        payload: dict[str, object],
        event_id: str | None = None,
        timestamp: float | None = None,
    ) -> ConversationEvent:
        """Record one event; *timestamp* keeps a replayed event's original time."""
        if event_id:
            existing = self._events_by_id.get(event_id)
            if existing is not None:
                return existing
        ev = ConversationEvent(
            event_id=event_id or str(uuid.uuid4()),
            kind=kind,
            payload=payload,
        )
        if timestamp is not None:
            ev.timestamp = timestamp
        if self._current_turn is not None:
            self._current_turn.events.append(ev)
        self._events_by_id[ev.event_id] = ev
        # Keep tool_group_count in sync before notifying subscribers so any
        # Live-block component that reads it gets the updated value immediately.
        if kind == "tool_complete":
            self.tool_group_count.set(self.tool_group_count.get() + 1)
        elif kind in ("text", "turn_start"):
            self.tool_group_count.set(0)
        elif kind == "user_message":
            self._title_from(ev)
        for sub in list(self._event_subscribers):
            try:
                sub(ev)
            except Exception:  # noqa: BLE001
                pass
        return ev

    def remember_events(self, events: list[ConversationEvent]) -> None:
        """Seed replayed event IDs without re-emitting or persisting them."""
        for event in events:
            self._events_by_id[event.event_id] = event
            if event.kind == "user_message":
                self._title_from(event)

    def _title_from(self, event: ConversationEvent) -> None:
        """Title the session after its first prompt, once (TUX-02)."""
        from agenthicc.subagents.delivery import RUNTIME_NOTICE_SOURCES

        if self.session_title() or event.payload.get("source") in RUNTIME_NOTICE_SOURCES:
            return
        text = event.payload.get("text")
        if isinstance(text, str):
            self.session_title.set(session_title_from(text))

    def _has_event_id(self, event_id: str) -> bool:
        """Return whether an event ID is already present in this projection."""
        return event_id in self._events_by_id

    def on_event(
        self,
        fn: Callable[[ConversationEvent], None],
    ) -> Callable[[], None]:
        """Subscribe to new conversation events. Returns unsubscribe callable."""
        self._event_subscribers.append(fn)
        return lambda: self._safely_remove_sub(fn)

    def _safely_remove_sub(self, fn: Callable[[ConversationEvent], None]) -> None:
        try:
            self._event_subscribers.remove(fn)
        except ValueError:
            pass


#: The longest title kept: AGX-05 titles a background session ``intent[:80]``.
SESSION_TITLE_MAX = 80


def session_title_from(prompt: str) -> str:
    """The title a prompt gives its session, or ``""`` (a slash command).

    The first non-empty line, with runs of whitespace collapsed and cut to
    :data:`SESSION_TITLE_MAX` characters, as AGX-05 titles a background
    session after its intent.
    """
    line = next((line for line in prompt.splitlines() if line.strip()), "")
    title = " ".join(line.split())
    if title.startswith("/"):
        return ""
    return title[:SESSION_TITLE_MAX]


# ── Input state ───────────────────────────────────────────────────────────────


class InputState:
    """Reactive state for the composer (input bar)."""

    def __init__(self) -> None:
        self.buf: Signal[list[str]] = Signal([], name="buf")
        self.cursor: Signal[int] = Signal(0, name="cursor")
        self.paste_condensed: Signal[bool] = Signal(False, name="paste_condensed")
        self.paste_label: Signal[str] = Signal("", name="paste_label")

    def update(
        self,
        buf: list[str],
        cursor: int,
        paste_condensed: bool = False,
        paste_label: str = "",
    ) -> None:
        self.buf.set(list(buf))
        self.cursor.set(cursor)
        self.paste_condensed.set(paste_condensed)
        self.paste_label.set(paste_label)

    def clear(self) -> None:
        self.update([], 0)


# ── Root application state ────────────────────────────────────────────────────


class AppState:
    """Root state container — single instance for the application lifetime."""

    def __init__(self) -> None:
        from agenthicc.tui.runtime.mode_manager import build_safe_mode
        from agenthicc.cli.context import CLIFlags

        self.conversation = ConversationStore()
        self.input = InputState()
        self.active_mode: Signal[RuntimeMode] = Signal(build_safe_mode(), name="active_mode")
        self.overlay: Signal[str] = Signal("", name="overlay")  # active overlay name
        self.modal_open: Signal[bool] = Signal(False, name="modal_open")
        # PRD-78: non-None when an agent tool is paused waiting for approval.
        self.pending_approval: Signal[ApprovalRequest | None] = Signal(
            None, name="pending_approval"
        )
        # Keep the cached display clock in sync with the authoritative prompt
        # state.  This is synchronous and idempotent; rendering and resizing
        # never need to inspect a wall clock to decide whether a wait is active.
        self.pending_approval.subscribe(self._sync_display_wait_state)
        # A dialog (an approval, a question or any overlay) holds notices raised
        # while it owns the screen (UXR-02 FR-5).
        self.pending_approval.subscribe(self._sync_dialog_state)
        self.modal_open.subscribe(self._sync_dialog_state)
        # PRD-81: holds WorkflowRun | None; set by WorkflowRunner during execution.
        self.workflow_run: Signal[WorkflowRun | None] = Signal(None, name="workflow_run")
        #: The handle's lifecycle and attempt budget for that run (UXR-04).
        self.workflow_progress: Signal[WorkflowProgress | None] = Signal(
            None, name="workflow_progress"
        )
        # AGX-09: the primary agent the next turn talks to (Tab cycles it).
        self.agent: Signal[str] = Signal("default", name="agent")
        # PRD-79: ephemeral CLI flags — frozen after startup, read by ApprovalGate etc.
        self.cli_flags: CLIFlags = CLIFlags()
        # AGX-13: the effective key bindings (replaced when the user's bindings
        # file changes) and the [ui] accessibility preferences.
        from agenthicc.config import UISettings
        from agenthicc.tui.actions import DEFAULT_ACTIONS
        from agenthicc.tui.keymap import Keymap

        self.keymap: Signal[Keymap] = Signal(Keymap.build(DEFAULT_ACTIONS), name="keymap")
        self.ui: Signal[UISettings] = Signal(UISettings(), name="ui")

    def _sync_display_wait_state(self) -> None:
        """Mirror prompt ownership into the conversation display clock."""
        self.conversation.set_display_paused(self.pending_approval() is not None)

    def _sync_dialog_state(self) -> None:
        """Tell the conversation whether a dialog owns the screen."""
        self.conversation.set_dialog_open(self.pending_approval() is not None or self.modal_open())

    @classmethod
    def create(cls) -> "AppState":
        return cls()

    def update_workflow_phase(
        self,
        *,
        workflow_name: str,
        phase_name: str,
        phase_index: int,
        total_phases: int,
        run_id: str,
        intent: str,
        model_id: str = "",
    ) -> None:
        """Atomically update all workflow TUI state from a phase's parameters.

        Replaces scattered ``dataclasses.replace(wf_run, ...) + workflow_run.set()``
        boilerplate in each phase method.  Creates a fresh ``WorkflowRun`` when
        no run is currently set.

        Parameters
        ----------
        workflow_name:  Registry name of the running workflow (e.g. ``"code_plan"``).
        phase_name:     Current phase identifier (e.g. ``"plan"``).
        phase_index:    0-based position of this phase in the workflow graph.
        total_phases:   Total phase count shown in the ``N/M`` status-bar counter.
        run_id:         UUID hex for the current run.
        intent:         Original user intent string.
        model_id:       Model string shown in phase display (optional).
        """
        import dataclasses as _dc
        from agenthicc.workflows.plugin import WorkflowRun

        current = self.workflow_run()
        if current is not None and _dc.is_dataclass(current):
            updated = _dc.replace(
                current,
                workflow_name=workflow_name,
                current_phase=phase_name,
                current_phase_index=phase_index,
                total_phases=total_phases,
                status="running",
                current_phase_model=model_id,
            )
        else:
            updated = WorkflowRun(
                run_id=run_id,
                workflow_name=workflow_name,
                intent=intent,
                current_phase=phase_name,
                current_phase_index=phase_index,
                total_phases=total_phases,
                status="running",
                current_phase_model=model_id,
            )
        self.workflow_run.set(updated)
