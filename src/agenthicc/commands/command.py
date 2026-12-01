"""Command dataclass, command context, and related type aliases.

The busy-run metadata in this module is deliberately declarative.  It tells
the session when a command may run; it never grants a handler extra access to
the active agent, tools, or provider.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable, Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Coroutine, Mapping
    from rich.console import Console
    from agenthicc.config import AgenthiccConfig
    from agenthicc.effort import EffortState
    from agenthicc.commands.registry import UnifiedCommandRegistry
    from agenthicc.skills.loader import SkillDef
    from agenthicc.runners.reload import ReloadReport, ReloadSurface
    from agenthicc.runners.authored import AuthoredPublisher
    from agenthicc.tools.base import ToolLike
    from agenthicc.tui.workspace.overlay import Overlay
    from agenthicc.tui.runtime.mode_manager import ModeManager
    from agenthicc.workflows.registry import WorkflowRegistry
    from agenthicc.runners.workflow_recovery import WorkflowRecoveryRecord
    from agenthicc.background.terminals import TerminalManager
    from agenthicc.tools.mcp_manager import McpSessionManager
    from agenthicc.runners.loop_scheduler import LoopManager
    from agenthicc.runners.startup import StartupCoordinator
    from agenthicc.tui.keymap_service import KeymapService
    from agenthicc.tui.loop_lag import LoopLagMonitor
    from agenthicc.tui.workspace.frames import FrameStats
    from agenthicc.schedules.manager import ScheduleManager
    from agenthicc.tui.workspace.notice import Severity
    from agenthicc.memory.tool_history import ToolHistoryRecoveryState
    from agenthicc.runners.model_catalog import ModelCatalog
    from agenthicc.runners.model_switch import ModelChoice
    from agenthicc.tui.conversation_store import AppState

__all__ = [
    "COMMAND_GROUPS",
    "Command",
    "CommandContext",
    "CommandHandler",
    "BusyPolicy",
    "BusyPolicyResolver",
    "UsageSnapshot",
    "MenuFactory",
    "CompletionsFactory",
    "CompletionContext",
    "ContextCompletionsFactory",
]


class BusyPolicy(StrEnum):
    """Allowed behaviour for a command submitted during an active run."""

    IMMEDIATE_READ_ONLY = "immediate-read-only"
    IMMEDIATE_CONTROL = "immediate-control"
    QUEUE = "queue"
    REJECT = "reject"


BusyPolicyResolver = Callable[[str], BusyPolicy]

#: Picker and help headings, in display order (TUX-05 §2.2). Built-in
#: commands are assigned one of the first four in ``commands/builtins.py``;
#: a command that names no group is an extension and shows under Plugins.
COMMAND_GROUPS: tuple[str, ...] = (
    "Session",
    "Agents",
    "Workflows",
    "Configuration",
    "Skills",
    "Plugins",
    "MCP",
)


@dataclass(frozen=True)
class UsageSnapshot:
    """Consistent local usage values exposed to the ``/usage`` command."""

    input_tokens: int
    output_tokens: int
    cost_usd: float
    active_run: bool
    queue_depth: int = 0
    usage_status: str = "complete"
    cost_status: str = "estimated"
    calls: int = 0
    known_calls: int = 0
    unavailable_calls: int = 0
    provisional_calls: int = 0
    durability_status: str = "durable"
    agent_tokens: int = 0
    wake_tokens: int = 0
    wake_calls: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class CommandContext:
    """Runtime state available to command handler functions.

    All command-needed state is held as direct fields — never access renderer
    attributes from command handlers; that caused NameErrors and silent failures
    when the renderer was a partial duck-type.
    """

    text: str  # full text submitted, e.g. "/model gpt-4o" or "$review src/"
    args: str  # everything after the command name, e.g. "gpt-4o"
    model: str  # model label string
    console: "Console"  # Rich Console
    config: "AgenthiccConfig"  # live, mutable config
    session_id: str = ""
    active_agent: str = "default"

    skills: "Mapping[str, SkillDef]" = field(default_factory=dict)
    command_registry: "UnifiedCommandRegistry | None" = None
    tools: "list[ToolLike] | None" = None
    tool_sources: "Mapping[str, str] | None" = None
    workflow_registry: "WorkflowRegistry | None" = None
    mcp_manager: "McpSessionManager | None" = None
    mode_manager: "ModeManager | None" = None
    terminal_manager: "TerminalManager | None" = None
    startup: "StartupCoordinator | None" = None
    frame_stats: "Callable[[], FrameStats | None] | None" = None
    loop_lag: "Callable[[], LoopLagMonitor | None] | None" = None
    wake_recoveries: "Callable[[], int] | None" = None
    keymap_service: "KeymapService | None" = None
    set_pending_skill: "Callable[[str], None] | None" = None
    set_pending_menu: "Callable[[Overlay], None] | None" = None
    close_overlay: "Callable[[], None] | None" = None
    set_pending_replay: "Callable[[str], None] | None" = None
    reload: "Callable[[frozenset[ReloadSurface]], Awaitable[ReloadReport]] | None" = None
    reload_report: "ReloadReport | None" = None
    capability_catalog: "Callable[[], str] | None" = None
    authored: "AuthoredPublisher | None" = None
    start_task: "Callable[[Coroutine[object, object, None]], object] | None" = None
    set_input_text: "Callable[[str], None] | None" = None
    usage_snapshot: "Callable[[], UsageSnapshot] | None" = None
    cancel_active: "Callable[[], bool] | None" = None
    # Workflow recovery callbacks are supplied by the interactive session.
    # Keeping them on the context prevents command handlers and overlays from
    # reaching into TUISession internals or constructing a second resume path.
    list_workflow_runs: "Callable[[], list[WorkflowRecoveryRecord]] | None" = None
    resume_workflow: "Callable[[str], bool] | None" = None
    repair_session_history: "Callable[[], ToolHistoryRecoveryState] | None" = None
    loop_manager: "LoopManager | None" = None
    schedule_manager: "ScheduleManager | None" = None
    schedule_repository_root: str = ""
    schedule_config_path: str = ""
    # Shows the agents hub over the conversation (AGX-05): a tab name or "".
    open_agents_hub: "Callable[[str], None] | None" = None
    toggle_dnd: "Callable[[], bool] | None" = None
    #: Moves focus to the subagent panel (AGX-08); ``None`` outside the TUI.
    open_subagents: "Callable[[], None] | None" = None
    #: Chooses the primary agent and says what happened (AGX-09); TUI only.
    select_agent: "Callable[[str], str] | None" = None
    #: Shows the primary-agent picker (AGX-09); TUI only.
    open_agent_picker: "Callable[[], None] | None" = None
    #: Uses a provider/model from the next turn and says so (TUX-05); TUI only.
    switch_model: "Callable[[ModelChoice], str] | None" = None
    #: Saves a provider/model as the default in the user configuration (TUX-05).
    save_model: "Callable[[ModelChoice], str] | None" = None
    #: The session's ``--effort``, ``/effort`` and configured effort, for reporting (PRD-267).
    effort: "EffortState | None" = None
    #: Uses a validated effort from the next provider request, a running turn's too (PRD-267); TUI only.
    set_effort: "Callable[[str], None] | None" = None
    #: The TUI's presentation state, for ``/status`` (TUX-02); TUI only.
    app_state: "AppState | None" = None
    #: Opens the transcript view: ``history``, ``logs`` or ``rewind`` (TUX-09); TUI only.
    open_transcript: Callable[[Literal["history", "logs", "rewind"]], None] | None = None
    #: Switches the fullscreen layout for the session; returns whether it is now on (TUX-09).
    toggle_fullscreen: Callable[[], bool] | None = None
    #: The session's model catalog, built the first time it is asked for so that a
    #: session that never uses ``/model`` completion never imports it (PRD-266); TUI only.
    model_catalog: "Callable[[], ModelCatalog] | None" = None

    #: Shows a transient status-line notice (TUX-08); TUI only.
    transient_notify: "Callable[[Severity, str], object] | None" = None

    def notify(
        self,
        severity: "Severity",
        text: str,
        *,
        body: str = "",
        actions: tuple[str, ...] = (),
    ) -> None:
        """Report a command's usage, error or result as one notice (TUX-08).

        An ``error`` or ``warning`` — and anything with a *body* — is a
        persistent notice printed with the command's output. A one-line
        ``info`` or ``success`` confirmation goes to the status line for a
        few seconds when the session offers one (``transient_notify``), and is
        printed as a notice otherwise (headless, tests).
        """
        if severity in ("info", "success") and not body and self.transient_notify is not None:
            self.transient_notify(severity, text)
            return
        from agenthicc.tui.workspace.notice import Notice

        self.console.print(Notice(severity, text, body, actions), highlight=False)


# A handler takes a CommandContext and returns True if it handled the command.
CommandHandler = Callable[[CommandContext], bool]

# A menu factory takes a CommandContext and returns a MenuWidget.
MenuFactory = Callable[[CommandContext], "Overlay"]

# A completions factory takes the args fragment and returns matching completions.
CompletionsFactory = Callable[[str], list[str]]


@dataclass(frozen=True)
class CompletionContext:
    """Live session state an argument completer may read (PRD-266).

    A :data:`CompletionsFactory` sees only the typed prefix. A completer that
    needs the session (``/model`` completes against the configured profiles and
    the endpoints they name) is a :data:`ContextCompletionsFactory`, and the
    session's trigger supplies this context. It is passed in rather than kept in
    a module global, because a built-in :class:`Command` is shared by every
    session in the process.
    """

    config: "AgenthiccConfig"
    #: The session's model catalog, built on first use; ``None`` outside a TUI session.
    model_catalog: "Callable[[], ModelCatalog] | None" = None


# A context-aware completions factory takes the args fragment and the session's context.
ContextCompletionsFactory = Callable[[str, CompletionContext], list[str]]


@dataclass
class Command:
    """Complete specification for a command or explicit skill trigger."""

    name: str  # canonical name, e.g. "/config" or "$review-code"
    description: str  # shown in dropdown right column
    group: str = "Plugins"  # one of COMMAND_GROUPS
    aliases: tuple[str, ...] = field(default_factory=tuple)  # e.g. ("/cfg",) or ("$review",)
    argument_hint: str = ""  # e.g. "[section.key=value]"

    # Exactly one of handler / menu_factory should be set (both is also fine:
    # the menu factory takes precedence when the command is typed standalone).
    handler: CommandHandler | None = None
    menu_factory: MenuFactory | None = None

    # PRD-45: source namespacing — "builtin" | "skill:<slug>" | "plugin:<stem>" | "mcp:<alias>"
    source_id: str = "builtin"

    # PRD-45: optional sub-command completions factory
    completions_factory: CompletionsFactory | None = None

    # PRD-266: sub-command completions that need the session (config, model catalog).
    # Set instead of ``completions_factory``, never beside it.
    completions_with_context: ContextCompletionsFactory | None = None

    # Busy-run policy.  Queue is intentionally the safe default for built-in
    # additions and all user/project command plugins.
    busy_policy: BusyPolicy = BusyPolicy.QUEUE
    busy_policy_resolver: BusyPolicyResolver | None = None

    @property
    def opens_menu(self) -> bool:
        return self.menu_factory is not None

    @property
    def is_skill(self) -> bool:
        """Whether this record belongs to the explicit skill namespace."""
        return self.group == "Skills" or self.source_id.startswith("skill:")

    def policy_for_args(self, args: str) -> BusyPolicy:
        """Return this command's policy for its parsed argument string.

        The resolver is expected to be pure.  The central classifier catches
        resolver failures and fails closed to queueing, so a broken plugin
        cannot accidentally run in the immediate lane.
        """
        if self.busy_policy_resolver is None:
            return self.busy_policy
        return self.busy_policy_resolver(args)

    def display_row(self) -> tuple[str, str, str]:
        """Return (name, argument_hint, description) for the /help table."""
        return self.name, self.argument_hint, self.description
