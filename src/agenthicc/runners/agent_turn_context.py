"""AgentTurnContext — typed configuration for a single agent turn (PRD-92).

All parameters that were previously passed as ``Any`` to ``_run_agent_turn``
are gathered here as a frozen dataclass with real types.  ``AgentTurnRunner``
reads from this context; call sites construct it and pass it to the runner.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from agenthicc.supervised_tasks import SupervisedTasks


@dataclass(frozen=True)
class QueuedMessageSource:
    """Session-owned source for input accepted during an agent turn.

    ``claim`` yields one FIFO message at a safe tool boundary.
    """

    claim: Callable[[], str | None]


_queued_message_source: ContextVar[QueuedMessageSource | None] = ContextVar(
    "agenthicc_queued_message_source", default=None
)
_provider_diagnostic_context: ContextVar[dict[str, str | int] | None] = ContextVar(
    "agenthicc_provider_diagnostic_context", default=None
)
_background_task_owner: ContextVar[SupervisedTasks | None] = ContextVar(
    "agenthicc_background_task_owner", default=None
)
_interactive_session: ContextVar[bool] = ContextVar("agenthicc_interactive_session", default=False)
_notice_source: ContextVar[NoticeSource | None] = ContextVar(
    "agenthicc_notice_source", default=None
)
_notice_guard: ContextVar[Callable[[], bool] | None] = ContextVar(
    "agenthicc_notice_guard", default=None
)
_idle_hold: ContextVar[bool] = ContextVar("agenthicc_idle_hold", default=False)
TurnInputReason = Literal["user_input", "notice"]
TurnInputSubscriber = Callable[[Callable[[TurnInputReason], None]], Callable[[], None]]
_turn_input_subscriber: ContextVar[TurnInputSubscriber | None] = ContextVar(
    "agenthicc_turn_input_subscriber", default=None
)


@contextmanager
def bind_turn_notices(
    source: NoticeSource | None,
    subscribe_input: TurnInputSubscriber | None = None,
    *,
    can_deliver: Callable[[], bool] | None = None,
) -> Iterator[None]:
    """Bind the notice source and input interruption for the current turn."""
    source_token = _notice_source.set(source)
    subscriber_token = _turn_input_subscriber.set(subscribe_input)
    guard_token = _notice_guard.set(can_deliver)
    try:
        yield
    finally:
        _notice_guard.reset(guard_token)
        _turn_input_subscriber.reset(subscriber_token)
        _notice_source.reset(source_token)


def current_notice_source() -> NoticeSource | None:
    guard = _notice_guard.get()
    return _notice_source.get() if guard is None or guard() else None


def turn_announces_terminals(manager: TerminalManager) -> bool:
    """Whether this turn is told when one of *manager*'s terminals ends (PRD-270).

    The delivery guard is not consulted: it defers a notice to a later boundary,
    it does not cancel one.
    """
    source = _notice_source.get()
    return source is not None and source.announces_terminals(manager)


@contextmanager
def bind_idle_hold() -> Iterator[None]:
    """Mark the turns in this scope as a background session that holds for its work.

    Such a session stays alive, idle, while a one-shot terminal or a background pool of
    its agent runs and wakes the agent when it ends (COMM-06, SUBAGENT-35). It does not
    wait for a service.
    """
    token = _idle_hold.set(True)
    try:
        yield
    finally:
        _idle_hold.reset(token)


def turn_holds_open() -> bool:
    """Whether this turn's session holds open for its terminals and pools, and stops services."""
    return _idle_hold.get()


def current_turn_input_subscriber() -> TurnInputSubscriber | None:
    return _turn_input_subscriber.get()


@contextmanager
def bind_background_task_owner(owner: SupervisedTasks, *, interactive: bool) -> Iterator[None]:
    """Bind the owning session supervisor to background work started by a turn.

    *interactive* says whether a person can answer at the next turn (the TUI);
    session defaults such as ``subagents.on_clarification`` follow it.
    """
    token = _background_task_owner.set(owner)
    interactive_token = _interactive_session.set(interactive)
    try:
        yield
    finally:
        _interactive_session.reset(interactive_token)
        _background_task_owner.reset(token)


def current_background_task_owner() -> SupervisedTasks | None:
    """Return the session supervisor bound to the current turn, if any."""
    return _background_task_owner.get()


def current_session_interactive() -> bool:
    """Whether the current turn belongs to an interactive (TUI) session."""
    return _interactive_session.get()


@contextmanager
def bind_queued_message_source(source: QueuedMessageSource) -> Iterator[None]:
    """Bind a session-owned input source to turns in the current task scope."""

    token = _queued_message_source.set(source)
    try:
        yield
    finally:
        _queued_message_source.reset(token)


def current_queued_message_source() -> QueuedMessageSource | None:
    """Return the input source bound to the current context, if any."""

    return _queued_message_source.get()


@contextmanager
def bind_provider_diagnostic_context(
    context: dict[str, str | int],
) -> Iterator[None]:
    """Bind bounded session/input correlation fields to provider failures.

    The mapping is intentionally mutable so a queued message source can update
    the active phase and message ID at the exact point it delivers that input.
    Callers must only store non-secret identifiers and small enum-like values.
    """
    token = _provider_diagnostic_context.set(context)
    try:
        yield
    finally:
        _provider_diagnostic_context.reset(token)


def current_provider_diagnostic_context() -> dict[str, str | int] | None:
    """Return the current turn's bounded provider diagnostic context."""
    return _provider_diagnostic_context.get()


if TYPE_CHECKING:
    from agenthicc.background.terminals import TerminalManager
    from agenthicc.subagents.delivery import NoticeSource
    from lauren_ai import IdempotencyLedger
    from lauren_ai._agents._runner import AgentRunnerBase
    from lauren_ai._memory import ShortTermMemory
    from agenthicc.config import ExecutionSettings
    from agenthicc.kernel.processor import EventProcessor
    from agenthicc.memory.router import MemoryRouter
    from agenthicc.memory.vector import SemanticIndex
    from agenthicc.mentions.cache import MentionCache
    from agenthicc.tools.approval import ApprovalBroker
    from agenthicc.tools.base import ToolLike
    from agenthicc.tools.surface import ToolSurfaceHolder
    from agenthicc.tools.mcp import McpToolRegistry
    from agenthicc.tools.mcp_manager import McpSessionManager
    from agenthicc.tui.conversation_store import AppState, ConversationStore
    from agenthicc.skills.loader import SkillPermissionSet, SkillDef
    from agenthicc.runners.reload import SurfaceHolder
    from agenthicc.runners.usage_ledger import UsageLedger
    from agenthicc.runners.prompt_contract import PromptContract
    from agenthicc.tools.workspace_access import WorkspaceAccessPolicy
    from agenthicc.agents.definitions import AgentSpec
    from agenthicc.agents.registry import AgentsRegistry
    from agenthicc.subagents.types import SubagentTypeRegistry
    from agenthicc.config import AgenthiccConfig, InstructionSettings


def _default_instruction_settings() -> "InstructionSettings":
    from agenthicc.config import InstructionSettings

    return InstructionSettings()


def _new_subagent_registry() -> "SubagentTypeRegistry":
    from agenthicc.subagents.types import DEFAULT_REGISTRY

    return DEFAULT_REGISTRY.copy()


class AgentTurnOptions(TypedDict):
    """Keyword arguments shared by workflow phase turn invocations."""

    runner: "AgentRunnerBase"
    processor: "EventProcessor"
    session_memory: "ShortTermMemory | None"
    conversation_id: NotRequired[str]
    max_agent_turns: int
    conv_store: "ConversationStore | None"
    app_state: "AppState | None"
    exec_cfg: "ExecutionSettings | None"
    skills: "SurfaceHolder[Mapping[str, SkillDef]] | None"
    skill_permissions: "SkillPermissionSet | None"
    mention_cache: "MentionCache | None"
    extra_tools: "list[ToolLike] | None"
    tool_surface: NotRequired["ToolSurfaceHolder | None"]
    tool_surface_generation: NotRequired[int | None]
    mcp_registry: "McpToolRegistry | McpSessionManager | None"
    active_agent: str
    completed_turns: int
    approval_svc: "ApprovalBroker | None"
    output_collector: "list[str] | None"
    command_outcomes: "list[dict[str, object]] | None"
    next_queued_message: NotRequired[Callable[[], str | None] | None]
    live_effort: NotRequired[Callable[[], str] | None]
    usage_ledger: NotRequired["UsageLedger | None"]
    browser_manager: NotRequired[object | None]
    system_prompt_suffix: str
    prompt_contract: NotRequired["PromptContract | None"]
    excluded_capabilities: NotRequired[frozenset[str]]
    allowed_tool_names: NotRequired[frozenset[str] | None]
    workspace_access: NotRequired["WorkspaceAccessPolicy | None"]
    provider_diagnostic_context: NotRequired[dict[str, str | int] | None]
    agent_spec: NotRequired["AgentSpec | None"]
    agents_registry: NotRequired["AgentsRegistry | None"]
    subagent_registry: NotRequired["SubagentTypeRegistry"]
    agent_config: NotRequired["AgenthiccConfig | None"]
    instructions: NotRequired["InstructionSettings"]


@dataclass(frozen=True)
class AgentTurnContext:
    """All configuration for one agent turn — immutable after construction.

    Pass to ``AgentTurnRunner(ctx).run()`` to execute the turn.
    """

    # ── required ──────────────────────────────────────────────────────────────
    text: str
    runner: "AgentRunnerBase"  # transport + signals
    processor: "EventProcessor"  # kernel event bus

    # ── memory ────────────────────────────────────────────────────────────────
    session_memory: "ShortTermMemory | None" = None
    conversation_id: str = ""
    max_agent_turns: int = 200
    subagent_wake_key: str | None = None

    # ── observability ─────────────────────────────────────────────────────────
    conv_store: "ConversationStore | None" = None
    app_state: "AppState | None" = None
    exec_cfg: "ExecutionSettings | None" = None

    # ── content injection ─────────────────────────────────────────────────────
    skills: "SurfaceHolder[Mapping[str, SkillDef]] | None" = None
    skill_permissions: "SkillPermissionSet | None" = None
    mention_cache: "MentionCache | None" = None
    extra_tools: "list[ToolLike] | None" = None
    tool_surface: "ToolSurfaceHolder | None" = None
    tool_surface_generation: int | None = None
    """Generation of the phase's already selected tools, when using extra_tools."""
    mcp_registry: "McpToolRegistry | McpSessionManager | None" = None

    # ── agent identity ────────────────────────────────────────────────────────
    active_agent: "str | None" = None  # None → "default"
    #: The primary agent's definition for a direct turn (AGX-09): its prompt,
    #: tool and capability allow-lists and ceiling restrict this turn.
    agent_spec: "AgentSpec | None" = None
    #: Definitions and provider profiles for ``@agent:NAME`` invocation (AGX-09).
    agents_registry: "AgentsRegistry | None" = None
    #: Session-owned base registry for spawn_subagents, before agent definitions project in.
    subagent_registry: "SubagentTypeRegistry" = field(default_factory=_new_subagent_registry)
    agent_config: "AgenthiccConfig | None" = None
    #: ``[instructions]``: whether and how much of the project instruction files
    #: this turn's system prompt carries (SUBAGENT-32). Every caller passes the
    #: session's own, so the off switch holds for every kind of turn.
    instructions: "InstructionSettings" = field(default_factory=_default_instruction_settings)
    completed_turns: int = 0

    # ── approval / hooks ──────────────────────────────────────────────────────
    approval_svc: "ApprovalBroker | None" = None
    workspace_access: "WorkspaceAccessPolicy | None" = None

    # ── memory (PRD-101) ──────────────────────────────────────────────────────
    memory_router: "MemoryRouter | None" = None
    semantic_index: "SemanticIndex | None" = None

    # ── output capture ────────────────────────────────────────────────────────
    output_collector: "list[str] | None" = None
    system_prompt_suffix: str = ""
    #: Structured workflow prompt/cache contract.  When present, changing
    #: phase content is rendered into the append-only user context rather than
    #: rebuilding the cacheable system prefix.
    prompt_contract: "PromptContract | None" = None
    #: Capability tags excluded from this turn's tool surface. Unannotated
    #: phase-control tools remain available.
    excluded_capabilities: frozenset[str] = frozenset()
    #: Optional exact tool-name allowlist for phase-local workflows.  ``None``
    #: preserves the normal full registry surface.
    allowed_tool_names: frozenset[str] | None = None

    # ── transport retry (PRD-126) ─────────────────────────────────────────────
    #: Absolute ``time.monotonic()`` deadline for retry scheduling.  When a turn
    #: timeout wraps the caller, this prevents scheduling a retry that cannot
    #: meaningfully run before the timeout fires.  ``None`` = no deadline.
    retry_deadline_monotonic: "float | None" = None

    # ── run resumption (PRD-129 Phase 3) ──────────────────────────────────────
    #: When re-driving a turn that a crash interrupted, the original turn id to
    #: reuse (so durable tool records line up).  ``None`` = a fresh turn.
    resume_turn_id: "str | None" = None
    #: A pre-seeded ``DurableIdempotencyLedger`` for the resumed turn, loaded with
    #: the tools the crashed attempt already ran.  ``None`` = build a fresh one.
    resume_ledger: "IdempotencyLedger | None" = None

    #: Structured outcomes from command tools used during this turn.
    command_outcomes: "list[dict[str, object]] | None" = None

    #: Claim one ordinary message queued during this turn after a tool batch
    #: finishes. The returned message is appended to the shared agent memory
    #: before the next model call; slash commands remain FIFO-gated until the
    #: outer turn is idle and can route them locally.
    next_queued_message: "Callable[[], str | None] | None" = None

    #: The session's live reasoning effort in stored form (empty: none set), read
    #: before every provider request of the turn so a ``/effort`` typed while the
    #: turn runs applies from the next request. ``None`` (headless, background and
    #: scheduled runs, subagent workers): the turn keeps ``exec_cfg``'s effort.
    live_effort: "Callable[[], str] | None" = None

    #: Canonical session-scoped provider usage accounting (PRD-157).
    usage_ledger: "UsageLedger | None" = None

    #: Session-scoped browser manager used to reset per-turn browser quotas.
    browser_manager: object | None = None

    #: Redacted session/attempt/input correlation for provider error events.
    provider_diagnostic_context: dict[str, str | int] | None = None

    def __post_init__(self) -> None:
        """Inherit an explicitly bound session input source when not overridden."""

        source = current_queued_message_source()
        if source is not None and self.next_queued_message is None:
            object.__setattr__(self, "next_queued_message", source.claim)
        diagnostic_context = current_provider_diagnostic_context()
        if self.provider_diagnostic_context is None and diagnostic_context is not None:
            object.__setattr__(self, "provider_diagnostic_context", diagnostic_context)
