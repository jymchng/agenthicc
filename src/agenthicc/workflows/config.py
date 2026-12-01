"""WorkflowConfig — all session-scoped singletons for WorkflowRunner (PRD-95)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lauren_ai._agents._runner import AgentRunnerBase
    from agenthicc.kernel.processor import EventProcessor
    from agenthicc.memory.router import MemoryRouter
    from agenthicc.memory.vector import SemanticIndex
    from collections.abc import Mapping
    from agenthicc.runners.reload import ReloadService, SurfaceHolder
    from agenthicc.tools.base import ToolLike
    from agenthicc.tools.surface import ToolSurfaceHolder
    from agenthicc.skills.loader import SkillDef
    from agenthicc.tui.conversation_store import ConversationStore, AppState
    from agenthicc.tools.approval import ApprovalBroker
    from agenthicc.tools.mcp import McpToolRegistry
    from agenthicc.tools.mcp_manager import McpSessionManager
    from agenthicc.mentions.cache import MentionCache
    from agenthicc.agents.registry import AgentsRegistry
    from agenthicc.subagents.types import SubagentTypeRegistry
    from agenthicc.config import AgenthiccConfig
    from agenthicc.workflows.plugin import WorkflowParams
    from lauren_ai._memory import ShortTermMemory
    from agenthicc.runners.workflow_handle import WorkflowRunHandle
    from agenthicc.runners.workflow_phase_subagents import PhaseSubagentHost
    from agenthicc.runners.usage_ledger import UsageLedger
    from agenthicc.tools.cloakbrowser import BrowserSessionManager
    from agenthicc.tools.workspace_access import WorkspaceScope, WorkspaceAccessPolicy
    from agenthicc.runners.startup import StartupCoordinator


def _new_subagent_registry() -> "SubagentTypeRegistry":
    from agenthicc.subagents.types import DEFAULT_REGISTRY

    return DEFAULT_REGISTRY.copy()


@dataclass(frozen=True)
class WorkflowConfig:
    """All session-scoped singletons passed to WorkflowRunner.

    Constructed once per TUI session; shared across all workflow runs in that
    session.  ``completed_turns`` is the only field that varies per run — use
    ``dataclasses.replace(config, completed_turns=n)`` to get a per-run copy.
    """

    conv_store: "ConversationStore"
    app_state: "AppState"
    processor: "EventProcessor"
    agent_runner: "AgentRunnerBase"
    approval_svc: "ApprovalBroker | None"
    cfg: "AgenthiccConfig"
    skills: "SurfaceHolder[Mapping[str, SkillDef]]"
    tool_surface: "ToolSurfaceHolder"
    mcp_registry: "McpToolRegistry | McpSessionManager | None"
    mention_cache: "MentionCache"
    agents_registry: "AgentsRegistry"
    subagent_registry: "SubagentTypeRegistry" = field(default_factory=_new_subagent_registry)
    memory_router: "MemoryRouter | None" = field(default=None)
    semantic_index: "SemanticIndex | None" = field(default=None)
    completed_turns: int = field(default=0)
    params: "WorkflowParams | None" = field(default=None)
    """Per-workflow tunable parameters (phase model overrides, etc.) — PRD-111."""
    terminal_wait_policies: dict[str, str] = field(default_factory=dict)
    """Phase-name to terminal policy map (PRD-149)."""
    next_queued_message: Callable[[], str | None] | None = None
    """Claim ordinary TUI input at a completed tool boundary, when present."""
    live_effort: Callable[[], str] | None = None
    """The session's reasoning effort, read before each provider request of a phase turn."""
    session_memory: "ShortTermMemory | None" = None
    """The session-wide provider conversation shared by direct/workflow turns."""
    conversation_id: str = ""
    """Stable session conversation identifier passed to lauren-ai."""
    workflow_handle: "WorkflowRunHandle | None" = None
    """Active workflow lifecycle handle, when this config runs a workflow."""
    phase_subagents: "PhaseSubagentHost | None" = None
    usage_ledger: "UsageLedger | None" = None
    """Session-scoped provider usage ledger (PRD-157)."""
    browser_manager: "BrowserSessionManager | None" = None
    """Session-owned browser lifecycle; live browser objects never enter checkpoints."""
    browser_tools: Iterable["ToolLike"] = field(default_factory=tuple)
    """Session-bound browser tools, materialized only when iterated."""
    workspace_scope: "WorkspaceScope | None" = None
    """Canonical filesystem roots for this workflow's parent session."""
    workspace_access: "WorkspaceAccessPolicy | None" = None
    """Mode-aware path policy shared with all phase turns and tools."""
    startup: "StartupCoordinator | None" = None
    reload_service: "ReloadService | None" = None
    """The session owner used to preview discovery of staged extensions."""
    """Session-owned readiness coordinator for deferred dependencies."""
    required_startup_phases: tuple[str, ...] = ()
    """Readiness phases a custom workflow must await before its first turn."""

    def extension_tools(self) -> list["ToolLike"]:
        """Read the current project and session browser tools for a phase."""
        return [*self.tool_surface.current().tools, *self.browser_tools]

    async def wait_for_startup(self, *phases: str) -> None:
        """Await session-owned readiness phases without creating new resources.

        Custom workflows should use this boundary for declared dependencies
        such as ``mcp``. The coordinator raises its typed dependency error for
        failed, cancelled, or never-started required phases.
        """
        names = phases or self.required_startup_phases
        if not names:
            return
        if self.startup is None:
            raise RuntimeError("startup readiness is unavailable for this workflow")
        await self.startup.wait_for(*names)
