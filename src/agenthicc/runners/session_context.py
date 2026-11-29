"""SessionContext — all session-scoped singletons (PRD-93).

No logic lives here.  ``TUISession`` reads from this context;
``_build_session_context`` constructs it.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Iterable
from dataclasses import InitVar, dataclass, field
from functools import cached_property
from pathlib import Path
from time import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agenthicc.agents.catalog import CapabilityCatalog
    from rich.console import Console
    from lauren_ai._agents._runner import AgentRunnerBase
    from agenthicc.memory.journaled import JournaledShortTermMemory
    from agenthicc.runners.session_conversation import SessionConversation
    from agenthicc.kernel.processor import EventProcessor
    from agenthicc.memory.router import MemoryRouter
    from agenthicc.memory.vector import SemanticIndex
    from agenthicc.tui.conversation_store import AppState
    from agenthicc.tui.runtime import CommandBus, ModeManager
    from agenthicc.tui.runtime.session_log import SessionEventLog
    from agenthicc.workflows.registry import WorkflowRegistry
    from agenthicc.agents.registry import AgentsRegistry
    from agenthicc.subagents.types import SubagentTypeRegistry
    from agenthicc.tools.approval import ApprovalBroker
    from agenthicc.mentions.cache import MentionCache
    from agenthicc.config import AgenthiccConfig
    from agenthicc.tui.trigger import TriggerManager
    from agenthicc.commands.registry import UnifiedCommandRegistry
    from agenthicc.plugins.discovery import PluginToolSet
    from agenthicc.tools.base import ToolLike
    from agenthicc.tools.mcp import McpToolRegistry
    from agenthicc.tools.mcp_manager import McpSessionManager
    from agenthicc.skills.loader import SkillDef
    from agenthicc.background.session_messages import SessionMessenger
    from agenthicc.background.terminals import TerminalManager
    from agenthicc.session_service import SessionService
    from agenthicc.runners.usage_ledger import UsageLedger
    from agenthicc.tools.cloakbrowser import BrowserSessionManager
    from agenthicc.tools.workspace_access import WorkspaceScope, WorkspaceAccessPolicy
    from agenthicc.runners.session_lease import SessionOwnerLease
    from agenthicc.runners.startup import StartupCoordinator
    from agenthicc.runners.run_coordinator import ResumePlan
    from agenthicc.runners.reload import ReloadService
    from agenthicc.runners.authored import AuthoredPublisher
    from agenthicc.runners.model_catalog import ModelCatalog
    from agenthicc.runners.workflow_stack import WorkflowStack
    from agenthicc.runners.tui_session import WorkflowStackBridge
    from asyncio import Task
    from agenthicc.effort import EffortState


def _new_effort_state() -> "EffortState":
    from agenthicc.effort import EffortState

    return EffortState()


@dataclass
class SessionContext:
    """All session-scoped singletons — no logic, just data.

    Pass to ``TUISession.__init__``; read via ``self._ctx`` inside the session.
    """

    # ── kernel ────────────────────────────────────────────────────────────────
    processor: "EventProcessor"
    app_state: "AppState"
    session_log: "SessionEventLog"

    # ── services ──────────────────────────────────────────────────────────────
    approval_svc: "ApprovalBroker"
    mode_manager: "ModeManager"
    command_bus: "CommandBus"

    # ── registries ────────────────────────────────────────────────────────────
    workflow_registry: "WorkflowRegistry"
    agents_registry: "AgentsRegistry"
    subagent_registry: "SubagentTypeRegistry"
    cmd_registry: "UnifiedCommandRegistry"
    trigger_registry: "TriggerManager"

    # ── resources ─────────────────────────────────────────────────────────────
    agent_runner: "AgentRunnerBase"
    session_conversation: "SessionConversation"
    mention_cache: "MentionCache"
    skills: InitVar[dict[str, SkillDef]]
    project_plugins: InitVar[PluginToolSet]
    mcp_registry: "McpToolRegistry | McpSessionManager | None"
    terminal_manager: "TerminalManager"

    # ── config ────────────────────────────────────────────────────────────────
    cfg: "AgenthiccConfig"
    session_id: str
    model_label: str

    # ── ui ────────────────────────────────────────────────────────────────────
    console: "Console"
    llm_config_error: str | None = None
    config_path: str | None = None

    # PRD-172: compatibility alias points at the one session-scoped manager;
    # no workflow or turn is allowed to create its own MCP registry.
    mcp_manager: "McpSessionManager | None" = None

    # ── memory (PRD-101) ──────────────────────────────────────────────────────
    memory_router: "MemoryRouter | None" = None
    semantic_index: "SemanticIndex | None" = None

    # ── run resumption (PRD-129 Phase 3) ──────────────────────────────────────
    #: A plan to re-drive a turn the prior session left incomplete (crash
    #: mid-turn).  ``None`` on a clean start.
    pending_resume: "ResumePlan | None" = None

    # ── extension lifecycle ──────────────────────────────────────────────────
    #: Canonical names loaded from normal slash-command plugin files.  Kept
    #: separately so a reload can restore built-ins after a plugin is removed.
    command_plugin_names: InitVar[tuple[str, ...]] = ()
    reload: ReloadService = field(init=False)
    _workspace_root: Path = field(init=False, repr=False)

    # ── client-neutral session boundary (PRD-150) ───────────────────────────
    session_service: "SessionService | None" = None
    kernel_projection_task: "Task[None] | None" = None

    # ── provider usage (PRD-157) ─────────────────────────────────────────────
    usage_ledger: "UsageLedger | None" = None

    # ── optional browser integration (PRD-159) ─────────────────────────────
    browser_manager: "BrowserSessionManager | None" = None
    browser_tools: "Iterable[ToolLike]" = field(default_factory=tuple)

    # ── messaging other sessions (COMM-05) ──────────────────────────────────
    #: Whether background sessions are enabled for this invocation; without them there
    #: is no other session to message. ``session_messenger`` is built from these.
    background_enabled: bool = False
    background_store_root: "Path | None" = None

    # ── reasoning effort (PRD-267) ──────────────────────────────────────────
    #: ``--effort``, ``/effort`` and ``[execution] effort`` for this session.
    #: ``cfg.execution.effort`` always holds the resolved value; this keeps the
    #: three inputs apart so ``/effort`` can report where the value came from.
    effort: "EffortState" = field(default_factory=_new_effort_state)

    # ── invocation configuration ────────────────────────────────────────────
    cfg_overrides: tuple[str, ...] = ()
    cfg_secret_overrides: tuple[str, ...] = ()

    # ── invocation selection ────────────────────────────────────────────────
    #: Explicit ``--workflow`` selection for the base frame.
    initial_workflow: InitVar[str | None] = None
    workflow_stack: WorkflowStack = field(init=False)
    workflow_bridge: WorkflowStackBridge = field(init=False, repr=False)
    opened_at: float = field(init=False, default_factory=time, repr=False)

    # ── workspace access (PRD-168) ──────────────────────────────────────────
    #: Canonical roots shared by filesystem tools, commands, mentions, and
    #: workflow turns.  The policy itself is also bound to the session task's
    #: context so legacy tool wrappers cannot silently create a second scope.
    workspace_scope: "WorkspaceScope | None" = None
    workspace_access: "WorkspaceAccessPolicy | None" = None

    # ── visual resume (PRD-158) ──────────────────────────────────────────────
    #: True when this TUI was opened against an existing session and should
    #: replay its persisted scroll transcript after the Live block mounts.
    resumed: bool = False

    # ── process ownership (PRD-171) ─────────────────────────────────────────
    #: The outer lease for every durable session attachment.  It is released
    #: by the owning runner after all session resources have been closed.
    owner_lease: "SessionOwnerLease | None" = None
    #: Goal run this session executes, when started by ``agenthicc run``.
    goal_run_id: str = ""

    # PRD-176: readiness/timing state shared by the TUI, headless runner, and
    # deferred optional integrations.  It is observational only; runtime
    # resources retain their existing ownership boundaries.
    startup: "StartupCoordinator | None" = None

    # ── model discovery for /model completion (PRD-266) ─────────────────────
    #: Set by the TUI session once it owns background tasks and an input session:
    #: where a model-list fetch runs, and what refreshes the open picker when one ends.
    model_catalog_schedule: "Callable[[Coroutine[object, object, None]], object] | None" = None
    model_catalog_updated: "Callable[[], None] | None" = None

    def __post_init__(
        self,
        skills: dict[str, SkillDef],
        project_plugins: PluginToolSet,
        command_plugin_names: tuple[str, ...],
        initial_workflow: str | None,
    ) -> None:
        from agenthicc.runners.reload import ReloadService
        from agenthicc.runners.tui_session import WorkflowStackBridge
        from agenthicc.runners.workflow_stack import WorkflowStack
        from agenthicc.subagents.policy import SubagentExecutionPolicy

        root = self.workspace_scope.primary_root if self.workspace_scope is not None else Path.cwd()
        self._workspace_root = root
        default_skill_directory = self.cfg.skills.default_skill_directory
        self.reload = ReloadService(
            processor=self.processor,
            project_dir=root / ".agenthicc",
            user_dir=Path.home() / ".agenthicc",
            workflow_registry=self.workflow_registry,
            command_registry=self.cmd_registry,
            subagent_registry=self.subagent_registry,
            skill_user_dir=Path(default_skill_directory).expanduser()
            if default_skill_directory
            else None,
            skills=skills,
            tools=project_plugins.all_tools,
            tool_sources=project_plugins.tool_sources(root / ".agenthicc"),
            command_plugin_names=command_plugin_names,
        )
        policy = SubagentExecutionPolicy.from_app_state(
            self.app_state, workspace_scope_identity=str(root)
        )
        assert policy is not None
        self.workflow_stack = WorkflowStack(
            policy,
            mode_default=self.app_state.active_mode().default_workflow,
            selection=initial_workflow,
            max_depth=self.cfg.workflow_stack_max_depth,
        )
        self.workflow_bridge = WorkflowStackBridge(self)
        if not self.resumed:
            self.workflow_bridge.sync()

    @cached_property
    def authored(self) -> AuthoredPublisher:
        """Load the publisher on the first publication or operator action."""
        from agenthicc.runners.authored import AuthoredPublisher

        return AuthoredPublisher(
            self._workspace_root,
            self.reload,
            self.processor,
            policy=self.cfg.security.authored_extension_policy,
        )

    @cached_property
    def session_messenger(self) -> SessionMessenger | None:
        """The messenger the agent's session tools use, built when a turn first needs it.

        ``None`` when ``[sessions] agent_messaging`` is off or background sessions are:
        then the session has neither ``list_sessions`` nor ``message_session``. Building
        it here and not in the context builder keeps the module out of the first prompt.
        """
        if not (self.cfg.sessions.agent_messaging and self.background_enabled):
            return None
        from agenthicc.background.session_messages import SessionMessenger
        from agenthicc.background.store import BackgroundStore

        return SessionMessenger(
            BackgroundStore(self.background_store_root),
            self.session_id,
            project_root=self._workspace_root,
        )

    @cached_property
    def model_catalog(self) -> ModelCatalog:
        """The model catalog, built the first time ``/model`` completion or a subcommand asks.

        Building it here and not in the context builder keeps the module (and the HTTP
        client behind it) out of the first prompt; a session that never completes a model
        never imports it. A degradation note is a transient notice, never a dialog.
        """
        from agenthicc.runners.model_catalog import ModelCatalog

        conversation = self.app_state.conversation
        catalog = ModelCatalog(self.cfg)
        catalog.bind(
            notify=lambda text: conversation.notify_transient(text, 6.0),
            schedule=self.model_catalog_schedule,
            on_updated=self.model_catalog_updated,
        )
        return catalog

    @cached_property
    def capability_catalog(self) -> CapabilityCatalog:
        from agenthicc.agents.catalog import CapabilityCatalog

        return CapabilityCatalog(self._workspace_root, self.session_id, self.reload, self.opened_at)

    @property
    def session_memory(self) -> "JournaledShortTermMemory":
        """The session's provider memory, folded from its journal on first use.

        The TUI loads it on a worker thread after the first frame (AGX-02);
        reading it earlier blocks until that fold completes.
        """
        return self.session_conversation.memory
