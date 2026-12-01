"""TUI session and the kernel-to-conversation bridge for foreground workflow frames."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import os
import sys
import threading
import uuid
from asyncio import sleep as _sleep_for_subagent_reconciliation
from collections.abc import Awaitable, Callable, Iterable, Iterator, MutableMapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NoReturn, TextIO, cast

from agenthicc.supervised_tasks import SupervisedTasks

log = logging.getLogger(__name__)
_SUBAGENT_RECONCILE_INTERVAL_S = 30.0


def _optional_field(value: object, name: str, default: object = None) -> object:
    """Read optional fields from lightweight UI test doubles and adapters."""
    try:
        return object.__getattribute__(value, name)
    except AttributeError:
        return default


def _restore_create_workflow_authoring(context: object) -> str | None:
    """Restore or discard a create_workflow package before its run is reset."""
    lease = _optional_field(context, "authoring_lease")
    if lease is None:
        return None
    from agenthicc.workflows.create_workflow.authoring import (
        AuthoringLease,
        read_authoring_lease,
        restore_authoring,
    )

    if not isinstance(lease, AuthoringLease):
        raise TypeError("create_workflow checkpoint has an invalid authoring lease")
    lease_status = read_authoring_lease(Path(lease.workspace_root), lease.workflow_name)
    if (
        lease_status is not None
        and lease_status.lease == lease
        and lease_status.status == "committed"
        and not os.path.lexists(lease.marker_path)
    ):
        return "committed"
    return restore_authoring(lease)


def _restore_create_workflow_authoring_from_checkpoint(checkpoint: object) -> str | None:
    """Restore a create_workflow package from a typed but non-resumable record."""
    payload = _optional_field(checkpoint, "context")
    if not isinstance(payload, dict):
        raise TypeError("create_workflow checkpoint has no valid typed context")
    from agenthicc.workflows.checkpoint import context_from_payload

    return _restore_create_workflow_authoring(context_from_payload(payload))


if TYPE_CHECKING:
    from agenthicc.runners.hosted_view import HostedView
    from agenthicc.kernel.events import Event
    from lauren_ai._agents._runner import AgentRunnerBase
    from lauren_ai._config import LLMConfig
    from lauren_ai._memory import ShortTermMemory
    from lauren_ai._signals import SignalBus
    from rich.console import Console

    from agenthicc.agents.registry import AgentsRegistry
    from agenthicc.background.agents_service import AgentsService
    from agenthicc.tui.notifications import NotificationSink, TerminalPresence, TurnNotifier
    from agenthicc.background.attention import TUIAttentionLease
    from agenthicc.background.settings import BackgroundSettings
    from agenthicc.background.supervisor import BackgroundSupervisor
    from agenthicc.background.terminals import TerminalManager
    from agenthicc.cli.context import CLIContext, CLIFlags
    from agenthicc.commands.busy_policy import BusyDecision
    from agenthicc.commands.command import Command, UsageSnapshot
    from agenthicc.config import (
        AgenthiccConfig,
        CloakBrowserSettings,
        ExecutionSettings,
        PlaywrightSettings,
    )
    from agenthicc.effort import EffortState
    from agenthicc.memory.tool_history import ToolHistoryRecoveryState
    from agenthicc.memory.vector import SemanticIndex
    from agenthicc.plugins.discovery import PluginToolSet
    from agenthicc.runners.first_run import FirstRun
    from agenthicc.runners.preflight import PreflightIssue
    from agenthicc.runners.agent_turn_context import TurnInputReason
    from agenthicc.runners.session_context import SessionContext
    from agenthicc.runners.startup import StartupCoordinator
    from agenthicc.runners.workflow_handle import WorkflowRunHandle
    from agenthicc.plugins.registry import ToolRegistry
    from agenthicc.runners.workflow_stack import WorkflowCall, WorkflowDelivery, WorkflowFrame
    from agenthicc.workflows.plugin import WorkflowProgressState
    from agenthicc.workflows.stack_tools import WorkflowToolScope
    from agenthicc.runners.workflow_profile import ResumeProviderProfile
    from agenthicc.runners.workflow_recovery import WorkflowRecoveryRecord
    from agenthicc.skills.loader import SkillDef
    from agenthicc.runners.reload import ReloadReport, ReloadSurface
    from agenthicc.subagents.pool import SubagentPool
    from agenthicc.runners.workflow_phase_subagents import PhaseSubagentHost
    from agenthicc.subagents.delivery import JournalNoticeSource, PendingNotice
    from agenthicc.tools.approval import ApprovalRequest, ApprovalRequester
    from agenthicc.tui.conversation_store import MessageQueue
    from agenthicc.tui.input.unified_session import TerminalHooks
    from agenthicc.tools.base import ToolLike
    from agenthicc.tools.cloakbrowser.session import BrowserSessionManager
    from agenthicc.tui.input.unified_session import UnifiedInputSession
    from agenthicc.tui.runtime import (
        BackgroundWorkCommand,
        CycleAgentCommand,
        InterruptAgentCommand,
        OpenAgentsHubCommand,
        OpenPaletteCommand,
        OpenShortcutsCommand,
        OpenSubagentsCommand,
        OpenTranscriptCommand,
        ScrollPaneCommand,
        SendMessageCommand,
    )
    from agenthicc.runners.model_switch import ModelChoice
    from agenthicc.tui.transcript.controller import TranscriptController, ViewKind
    from agenthicc.tui.workspace import Workspace
    from agenthicc.tui.workspace.overlays.palette import PaletteItem
    from agenthicc.tui.workspace.agents_hub import HubResult
    from agenthicc.tui.workspace.dialog import DialogSettings
    from rich.console import RenderableType
    from agenthicc.tui.workspace.overlay import Overlay
    from agenthicc.tui.workspace.overlays.questions import AnswerContext
    from agenthicc.tui.workspace.overlays.subagents import TranscriptTarget
    from agenthicc.subagents.types import SubagentTypeRegistry
    from agenthicc.workflows.plugin import WorkflowPlugin
    from agenthicc.workflows.registry import WorkflowRegistry


def _build_agent_runner(
    llm_config: Callable[[], LLMConfig] | None,
    *,
    cassette_dir: Path | None = None,
    startup: StartupCoordinator | None = None,
) -> _LazyAgentRunner | None:
    """Return a proxy that constructs lauren-ai's runner on demand.

    Building the provider config, transport and runner imports lauren-ai, one
    of the largest local startup costs. The TUI warms the proxy up on a worker
    thread after its first frame (AGX-02); otherwise the first agent turn
    constructs it. The proxy preserves the private transport/signal contract
    used by AgentTurnRunner.
    """
    if llm_config is None:
        return None
    return _LazyAgentRunner(llm_config, cassette_dir=cassette_dir, startup=startup)


def _prepare_startup_dependency(ctx: SessionContext, phase: str) -> None:
    """Materialize a dependency explicitly declared by a workflow.

    Most readiness phases are already started by session construction or the
    post-frame coordinator. Provider and browser phases are deliberately
    demand-driven, however. A workflow that declares either as required must
    be allowed to opt into that cost before its first agent turn; it must not
    wait forever for a lazy proxy that has not yet been touched.
    """
    resource: object
    if phase == "provider":
        resource = ctx.agent_runner
    elif phase == "browser":
        resource = ctx.browser_manager
    else:
        return
    # Only the lazy proxies defer construction; a real runner or browser
    # manager is already prepared.
    if isinstance(resource, (_LazyAgentRunner, _LazyBrowserSession)):
        resource.prepare()


async def _run_agent_turn(*args: object, **kwargs: object) -> None:
    """Lazy compatibility shim retained for TUI tests and integrations."""
    from agenthicc.runners.agent_turn import _run_agent_turn as run_agent_turn

    typed_runner = cast("Callable[..., Awaitable[None]]", run_agent_turn)
    await typed_runner(*args, **kwargs)


def _preserve_interrupted_memory(memory: ShortTermMemory | None) -> bool:
    """Lazy compatibility shim for the interruption recovery path."""
    from agenthicc.runners.agent_turn import (
        _preserve_interrupted_memory as preserve,
    )

    return preserve(memory)


class _LazySignalBus:
    """Share one signal bus across provider-scoped lazy runner forks."""

    def __init__(self) -> None:
        self._bus: SignalBus | None = None
        self._lock = threading.Lock()

    def get(self) -> SignalBus:
        with self._lock:
            if self._bus is None:
                from lauren_ai._signals import SignalBus

                self._bus = SignalBus()
            return self._bus


class _LazyAgentRunner:
    """First-use proxy for lauren-ai's provider runner."""

    def __init__(
        self,
        llm_config: Callable[[], LLMConfig],
        *,
        cassette_dir: Path | None,
        startup: StartupCoordinator | None = None,
        signal_state: _LazySignalBus | None = None,
    ) -> None:
        self._llm_config = llm_config
        self._cassette_dir = cassette_dir
        self._startup = startup
        self._delegate: AgentRunnerBase | None = None
        self._signal_state = signal_state or _LazySignalBus()
        # The warm-up thread and the event loop may race to build the runner;
        # whichever loses waits for the same instance.
        self._lock = threading.Lock()

    @property
    def _signals(self) -> SignalBus:
        return self._signal_state.get()

    def for_execution(
        self,
        execution: ExecutionSettings,
        *,
        conversation_id: str,
    ) -> _LazyAgentRunner:
        """Fork a lazy runner without constructing this runner's provider."""
        from functools import partial

        from agenthicc.config import build_llm_config

        return _LazyAgentRunner(
            partial(build_llm_config, execution, conversation_id=conversation_id),
            cassette_dir=self._cassette_dir,
            startup=None,
            signal_state=self._signal_state,
        )

    def _ensure(self) -> AgentRunnerBase:
        delegate = self._delegate
        if delegate is not None:
            return delegate
        from agenthicc.runners.startup import ReadinessState

        startup = self._startup
        if startup is None or startup.report("provider").state is ReadinessState.LOADING:
            # Unobserved, or a warm-up thread owns the phase report.
            return self._materialize()
        startup.begin("provider", deferred=True)
        try:
            delegate = self._materialize()
        except Exception as exc:
            startup.finish(
                "provider",
                ReadinessState.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        startup.finish("provider")
        return delegate

    def _materialize(self) -> AgentRunnerBase:
        """Build the runner exactly once; safe to call from a worker thread."""
        with self._lock:
            if self._delegate is None:
                self._delegate = self._create()
            return self._delegate

    def _create(self) -> AgentRunnerBase:
        """Build the real runner, importing lauren-ai only on demand."""
        from lauren_ai._agents._runner import AgentRunnerBase
        from lauren_ai._module import _build_transport

        transport = _build_transport(self._llm_config())
        if self._cassette_dir is not None:
            from agenthicc.testing.recording_transport import RecordingTransport

            self._cassette_dir.mkdir(parents=True, exist_ok=True)
            transport = RecordingTransport(transport, self._cassette_dir / "cassette.jsonl")
        return AgentRunnerBase(transport=transport, signals=self._signals)

    async def warm_up(self) -> None:
        """Build the runner on a worker thread, recording the provider phase.

        A failure is recorded as a failed ``provider`` phase and re-raised; the
        agent-operation boundary reports it when a turn needs the provider.
        """
        if self._delegate is not None:
            return
        startup = self._startup
        if startup is None:
            await asyncio.to_thread(self._materialize)
            return
        await startup.run(
            "provider",
            lambda: asyncio.to_thread(self._materialize),
            deferred=True,
        )

    def prepare(self) -> AgentRunnerBase:
        """Explicitly prepare the provider for a declared workflow dependency."""
        return self._ensure()

    def __getattr__(self, name: str) -> object:
        return getattr(self._ensure(), name)


class _LazyBrowserSession:
    """Defer optional browser module imports until browser work is selected."""

    def __init__(
        self,
        backend: str,
        settings: object,
        conversation_id: str,
        workspace_root: Path,
        startup: StartupCoordinator | None = None,
    ) -> None:
        self._backend = backend
        self._settings = settings
        self._conversation_id = conversation_id
        self._workspace_root = workspace_root
        self._startup = startup
        self._delegate: BrowserSessionManager | None = None
        self._pending_checkpoint: dict[str, object] | None = None

    def _ensure(self) -> BrowserSessionManager:
        if self._delegate is not None:
            return self._delegate
        from agenthicc.runners.startup import ReadinessState

        startup = self._startup
        if startup is not None and not startup.closed:
            startup.begin("browser", deferred=True)
        try:
            delegate = self._create_delegate()
            self._delegate = delegate
        except Exception as exc:
            if startup is not None and not startup.closed:
                detail = (
                    f"optional {self._backend} backend is unavailable; install its extra"
                    if isinstance(exc, ImportError)
                    else f"{type(exc).__name__}: {exc}"
                )
                startup.finish("browser", ReadinessState.FAILED, error=detail)
            raise
        if startup is not None and not startup.closed:
            startup.finish("browser")
        return delegate

    def _create_delegate(self) -> BrowserSessionManager:
        """Import and construct the selected backend only on capability use."""
        if self._backend == "playwright":
            from agenthicc.tools.playwright import create_playwright_session

            delegate = create_playwright_session(
                cast("PlaywrightSettings", self._settings),
                conversation_id=self._conversation_id,
                workspace_root=self._workspace_root,
            )
        elif self._backend == "cloakbrowser":
            from agenthicc.tools.cloakbrowser import create_browser_session

            delegate = create_browser_session(
                cast("CloakBrowserSettings", self._settings),
                conversation_id=self._conversation_id,
                workspace_root=self._workspace_root,
            )
        else:
            raise RuntimeError(f"unsupported browser backend: {self._backend}")
        self._delegate = delegate
        try:
            self._restore_pending_checkpoint()
        except Exception:
            # Do not leave a partially restored backend looking ready. The
            # next explicit browser operation may retry after the checkpoint
            # or dependency issue has been repaired.
            self._delegate = None
            raise
        return delegate

    def prepare(self) -> object:
        """Explicitly prepare the backend for a declared workflow dependency."""
        return self._ensure()

    async def close_session(self) -> None:
        """Do not import or initialize a browser solely during shutdown."""
        if self._delegate is not None:
            await self._delegate.close_session()

    def reset_turn_budget(self) -> None:
        """Reset browser accounting without starting an unused backend."""
        if self._delegate is not None:
            self._delegate.reset_turn_budget()

    def checkpoint_payload(self) -> dict[str, object]:
        """Return empty browser state until a browser has actually been used."""
        return self._delegate.checkpoint_payload() if self._delegate is not None else {}

    def restore_checkpoint(self, payload: dict[str, object]) -> None:
        """Remember checkpoint state without importing a browser backend."""
        if self._delegate is None:
            self._pending_checkpoint = payload
            return
        self._delegate.restore_checkpoint(payload)

    def _restore_pending_checkpoint(self) -> None:
        if self._pending_checkpoint is None or self._delegate is None:
            return
        self._delegate.restore_checkpoint(self._pending_checkpoint)
        self._pending_checkpoint = None

    def __getattr__(self, name: str) -> object:
        return getattr(self._ensure(), name)


class _LazyBrowserTools:
    """Iterable tool collection whose backend factory runs at first iteration."""

    def __init__(
        self,
        backend: str,
        manager: _LazyBrowserSession,
        startup: StartupCoordinator | None = None,
    ) -> None:
        self._backend = backend
        self._manager = manager
        self._startup = startup
        self._tools: list[object] | None = None

    def _ensure(self) -> list[object]:
        if self._tools is not None:
            return self._tools
        from agenthicc.runners.startup import ReadinessState

        startup = self._startup
        if startup is not None and not startup.closed:
            startup.begin("browser", deferred=True)
        try:
            if self._backend == "playwright":
                from agenthicc.tools.playwright import make_playwright_tools

                self._tools = list(
                    make_playwright_tools(cast("BrowserSessionManager", self._manager))
                )
            elif self._backend == "cloakbrowser":
                from agenthicc.tools.cloakbrowser import make_cloakbrowser_tools

                self._tools = list(
                    make_cloakbrowser_tools(cast("BrowserSessionManager", self._manager))
                )
            else:
                self._tools = []
        except Exception as exc:
            if startup is not None and not startup.closed:
                detail = (
                    f"optional {self._backend} backend is unavailable; install its extra"
                    if isinstance(exc, ImportError)
                    else f"{type(exc).__name__}: {exc}"
                )
                startup.finish("browser", ReadinessState.FAILED, error=detail)
            raise
        if startup is not None and not startup.closed:
            startup.finish("browser")
        return self._tools

    def __iter__(self) -> Iterator[object]:
        return iter(self._ensure())


class _LazySemanticIndex:
    """Keep vector-store imports off startup while preserving memory tooling."""

    def __init__(self, startup: StartupCoordinator | None = None) -> None:
        self._delegate: SemanticIndex | None = None
        self._startup = startup

    def _ensure(self) -> SemanticIndex:
        if self._delegate is None:
            from agenthicc.runners.startup import ReadinessState

            startup = self._startup
            if startup is not None and not startup.closed:
                startup.begin("semantic_index", deferred=True)
            try:
                from agenthicc.memory.vector import SemanticIndex

                self._delegate = SemanticIndex()
            except Exception as exc:
                if startup is not None and not startup.closed:
                    startup.finish(
                        "semantic_index",
                        ReadinessState.FAILED,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                raise
            if startup is not None and not startup.closed:
                startup.finish("semantic_index")
        return self._delegate

    async def add(self, doc_id: str, text: str, embedding: list[float] | None = None) -> str:
        return await self._ensure().add(doc_id, text, embedding)

    async def search(self, query: str, top_k: int = 5) -> list[tuple[str, float]]:
        return await self._ensure().search(query, top_k)

    def index_in_background(self, doc_id: str, text: str) -> None:
        self._ensure().index_in_background(doc_id, text)

    async def aclose(self) -> None:
        """Finish background indexing; an index that was never built has none."""
        if self._delegate is not None:
            await self._delegate.aclose()

    def __len__(self) -> int:
        return len(self._ensure())


def _fmt_exc(exc: BaseException) -> str:
    """Format an exception as 'ExceptionType: message' for scroll-buffer display.

    Never returns a bare ``str(exc)`` — the exception class name is always
    included so users can identify the failure type (e.g. ``ReadTimeout``).
    A failed agent turn's exception is reported by its own copy instead
    ("No API key for anthropic."), so provider text never reaches the
    transcript or a checkpoint (TUX-08).
    """
    from agenthicc.runners.failure_kinds import reported_failure

    reported = reported_failure(exc)
    if reported is not None:
        return str(reported.get("message", ""))
    name = type(exc).__name__
    msg = str(exc).strip()
    return f"{name}: {msg}" if msg else name


def _declared_failure_kind(exc: object) -> object:
    """Return the ``failure_kind`` the exception's class declares, if any.

    Read from the class dictionaries along the MRO rather than with ``getattr``
    so an exception can advertise its recovery category without spending the
    repository's ``getattr`` budget, and so an *inherited* declaration is found
    even when the subclass itself declares nothing.
    """
    for klass in type(exc).__mro__:
        if "failure_kind" in klass.__dict__:
            return klass.__dict__["failure_kind"]
    return None


def _workflow_progress_state(handle: WorkflowRunHandle) -> WorkflowProgressState:
    """How the status line says the run stands: ``paused`` by the person, ``stopped``, or neither."""
    if handle.lifecycle in {"complete", "discarded"}:
        return "done"
    if handle.stopped:
        return "stopped"
    if handle.lifecycle in {"paused", "pausing"}:
        return "paused"
    return "running"


def _workflow_failure_kind(exc: object) -> str:
    """Map common workflow exception classes to stable recovery categories.

    An exception may declare its own category with a ``failure_kind`` class
    attribute (``PhaseTopologyError`` declares ``"configuration"``).  A declared
    value wins over the wording heuristics so a profile/topology mismatch is
    reported as a configuration error by type, not because its message happened
    to contain the word "profile".
    """
    from agenthicc.runners.workflow_handle import WorkflowFailureKind, classify_workflow_failure

    declared = _declared_failure_kind(exc)
    if isinstance(declared, str) and declared in {kind.value for kind in WorkflowFailureKind}:
        return declared
    disposition = classify_workflow_failure(exc)
    text = str(exc).lower()
    if disposition.kind == "workflow_error" and any(
        marker in text for marker in ("config", "profile")
    ):
        return "configuration"
    return disposition.kind


def _reset_terminal_on_exit() -> None:
    try:
        sys.stdout.write("\x1b[m\x1b[?2004l\x1b[?25h")
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        import termios as _tm

        settings = _tm.tcgetattr(0)
        settings[3] |= _tm.ECHO | _tm.ICANON | _tm.ISIG
        _tm.tcsetattr(0, _tm.TCSAFLUSH, settings)
    except Exception:  # noqa: BLE001
        pass


from agenthicc.runners.failure_trace import record_advisory_failure  # noqa: E402
from agenthicc.runners.session_lease import (  # noqa: E402
    SessionAlreadyActiveError,
    SessionOpenCoordinator,
    SessionOwnerLease,
    SessionStorageError,
    format_session_conflict,
)
from agenthicc.tui.runtime.session_log import (  # noqa: E402
    SessionEventLog,
    create_session_id,
    find_latest_session_for_cwd,
    load_session_agent,
    load_session_mode,
    register_session,
    touch_session,
    update_session_agent,
    update_session_mode,
)

_SESSIONS_DIR = Path.home() / ".agenthicc" / "sessions"
# Slash commands that hand the foreground session to the background service.
_BACKGROUND_HANDOFF_COMMANDS = frozenset({"/bg", "/background", "/detach"})

# Module-level alias so tests that monkeypatch this name on the module work.
_find_latest_session_for_cwd = find_latest_session_for_cwd


@dataclass(frozen=True)
class _ExtensionDiscovery:
    """Results produced off the event loop by deferred extension loading."""

    skills: dict[str, SkillDef]
    project_plugins: PluginToolSet
    project_commands: list[Command]
    agents_registry: AgentsRegistry
    subagent_registry: SubagentTypeRegistry
    installed_skills: int = 0
    diagnostics: tuple[object, ...] = ()


_EXTENSION_RESULT_CACHE: dict[str, _ExtensionDiscovery] = {}


def _discover_extensions_sync(
    cfg: "AgenthiccConfig",
    *,
    subagent_registry: "SubagentTypeRegistry | None" = None,
) -> _ExtensionDiscovery:
    """Discover extensions without mutating live state or process registries."""
    from agenthicc.agents.registry import build_agents_registry
    from agenthicc.commands.plugin_loader import discover_command_plugins
    from agenthicc.plugins.discovery import discover_project_tools
    from agenthicc.runners.discovery_cache import (
        fingerprint_sources,
        read_discovery_cache,
        write_discovery_cache,
    )
    from agenthicc.subagents.types import DEFAULT_REGISTRY
    from agenthicc.skills.bootstrap import bootstrap_default_skills
    from agenthicc.skills.loader import discover_skills_with_diagnostics

    base_subagent_registry = (
        DEFAULT_REGISTRY.copy() if subagent_registry is None else subagent_registry.copy()
    )

    skill_global_dir = (
        Path(cfg.skills.default_skill_directory).expanduser()
        if cfg.skills.default_skill_directory
        else Path.home() / ".agenthicc"
    )
    installed_skills = bootstrap_default_skills(
        global_dir=skill_global_dir,
        enabled=cfg.skills.install_default_skills,
    )
    # Skills live in ``<global dir>/skills``; fingerprinting the global
    # directory itself would walk every session journal and log under it.
    source_roots = (
        skill_global_dir / "skills",
        Path(".agenthicc") / "skills",
        Path.home() / ".agenthicc" / "tools",
        Path(".agenthicc") / "tools",
        Path.home() / ".agenthicc" / "commands",
        Path(".agenthicc") / "commands",
        Path.home() / ".agenthicc" / "agents",
        Path(".agenthicc") / "agents",
        Path.home() / ".agenthicc" / "workflows",
        Path(".agenthicc") / "workflows",
    )
    source_fingerprint = fingerprint_sources(source_roots)
    fingerprint_key = str(source_fingerprint["fingerprint"])
    cache_path = Path(".agenthicc") / "cache" / "extension-discovery.json"
    # The persistent record is intentionally metadata-only.  Reuse live
    # objects only within this process and only after recomputing the source
    # fingerprint, so deleted/changed/unreadable files invalidate naturally.
    previous = read_discovery_cache(cache_path)
    cached = _EXTENSION_RESULT_CACHE.get(fingerprint_key)
    if cached is not None:
        if previous is None or previous.get("fingerprint") != fingerprint_key:
            try:
                write_discovery_cache(cache_path, source_fingerprint)
            except OSError:
                log.debug("could not refresh extension discovery cache", exc_info=True)
        subagent_registry = base_subagent_registry.copy()
        for plugin_result in cached.project_plugins.results:
            for subagent_spec in plugin_result.subagent_types:
                subagent_registry.register(subagent_spec)
                aggregator = cached.subagent_registry.get_aggregator(subagent_spec.name)
                if aggregator is not None:
                    subagent_registry.register_aggregator(aggregator)
            for subagent_hook in plugin_result.subagent_hooks:
                subagent_registry.register_hook(subagent_hook)
        return replace(cached, subagent_registry=subagent_registry)
    skill_discovery = discover_skills_with_diagnostics(
        project_dir=Path(".agenthicc"),
        user_dir=skill_global_dir,
    )
    subagent_registry = base_subagent_registry.copy()
    project_plugins = discover_project_tools(
        project_dir=Path(".agenthicc"),
        user_dir=Path.home() / ".agenthicc",
        subagent_registry=subagent_registry,
    )
    project_commands = discover_command_plugins(
        project_dir=Path(".agenthicc"),
        user_dir=Path.home() / ".agenthicc",
    ).all_commands
    agents_registry = build_agents_registry(
        project_dir=Path(".agenthicc"),
        user_dir=Path.home() / ".agenthicc",
        load_external=True,
    )
    result = _ExtensionDiscovery(
        skills=skill_discovery.skills,
        project_plugins=project_plugins,
        project_commands=list(project_commands),
        agents_registry=agents_registry,
        subagent_registry=subagent_registry,
        installed_skills=installed_skills,
        diagnostics=tuple(skill_discovery.diagnostics),
    )
    _EXTENSION_RESULT_CACHE[fingerprint_key] = result
    try:
        write_discovery_cache(cache_path, source_fingerprint)
    except OSError:
        log.debug("could not write extension discovery cache", exc_info=True)
    return result


def _apply_extension_discovery(
    ctx: SessionContext, discovery: _ExtensionDiscovery, workflows: WorkflowRegistry
) -> None:
    """Publish validated startup discovery on the event-loop owner."""
    from agenthicc.plugins.discovery import warn_conflicts

    ctx.reload.install_initial(
        skills=discovery.skills,
        tools=discovery.project_plugins.all_tools,
        tool_sources=discovery.project_plugins.tool_sources(Path(".agenthicc")),
        commands=discovery.project_commands,
        workflows=workflows,
    )
    ctx.agents_registry.replace_with(discovery.agents_registry)
    ctx.subagent_registry.replace_with(discovery.subagent_registry)
    _check_session_agent(ctx)
    if discovery.project_plugins.all_tools:
        warn_conflicts(discovery.project_plugins)


def _check_session_agent(ctx: SessionContext) -> None:
    """Fall back to ``default`` when the session's agent no longer exists (AGX-09).

    An explicit ``--agent`` was checked at startup; this covers the agent a
    resumed session last used and the project's default, either of which may
    have been deleted or become invalid since.
    """
    from agenthicc.agents.selection import DEFAULT_AGENT

    name = ctx.app_state.agent()
    spec = ctx.agents_registry.get(name)
    if spec is None or not spec.primary:
        ctx.app_state.agent.set(DEFAULT_AGENT)
        ctx.app_state.conversation.notify_transient(
            f"Agent {name!r} is not available; talking to {DEFAULT_AGENT}. /agent chooses another."
        )


def _discover_workflow_registry_sync() -> WorkflowRegistry:
    """Load external workflow modules outside the interactive event loop."""
    from agenthicc.workflows.registry import build_workflow_registry

    return build_workflow_registry(
        project_dir=Path(".agenthicc"),
        user_dir=Path.home() / ".agenthicc",
        load_external=True,
    )


# ── session construction ──────────────────────────────────────────────────────


def _trust_the_terminal_size(environ: MutableMapping[str, str], *, is_terminal: bool) -> None:
    """Drop a stale ``COLUMNS`` / ``LINES`` so the live block uses the real size.

    Rich, like :func:`shutil.get_terminal_size`, takes ``$COLUMNS`` and
    ``$LINES`` over what the terminal reports. A shell that exports them (a
    login script, a multiplexer, an IDE) leaves the size it started with in the
    environment for good, so after a resize or in a narrower pane the text is
    wrapped for one width and drawn at another: lines are cut and the live block
    is repainted over itself. On a real terminal the kernel's answer is the only
    right one; without one (a pipe, a test) the variables stay in force.
    """
    if not is_terminal:
        return
    environ.pop("COLUMNS", None)
    environ.pop("LINES", None)


def _apply_startup_theme(console: Console, cfg: AgenthiccConfig) -> None:
    """Choose the session's theme and glyphs before anything is drawn (TUX-01).

    ``auto`` asks the terminal for its background (OSC 11 followed by a DA1
    sentinel, only on an interactive terminal; it returns as soon as the
    terminal answers DA1, at most 500 ms). A theme that cannot be loaded falls back to
    ``auto`` and says so once.
    """
    from rich.markup import escape

    from agenthicc.tui.terminal.backend import get_backend
    from agenthicc.tui.theme import resolve_theme, use_theme

    ui = cfg.ui
    background: tuple[int, int, int] | None = None
    if ui.theme == "auto" and "NO_COLOR" not in os.environ and console.is_terminal:
        backend = get_backend()
        if backend.is_interactive():
            background = backend.query_background(0.5)
    theme, notices = resolve_theme(
        ui.theme,
        ui.glyphs,
        env=os.environ,
        screen_reader=ui.screen_reader,
        background=background,
        cwd=Path.cwd(),
        encoding=console.encoding,
    )
    use_theme(theme)
    for notice in notices:
        console.print(f"[{theme.palette.warning}]! {escape(notice)}[/]")


def _session_effort(cfg: AgenthiccConfig, flag: str | None) -> EffortState:
    """A new session's effort inputs: the process's ``--effort`` and the loaded config's.

    The CLI validates ``--effort`` when it parses; a value that reaches here
    from a recorded background launch is validated again, so a damaged record
    fails with one bounded line instead of reaching a request.
    """
    from agenthicc.effort import EffortError, EffortState, parse_effort

    try:
        stored = parse_effort(flag) if flag else ""
    except EffortError as exc:
        raise ValueError(f"--effort: {exc}") from exc
    return EffortState(flag=stored, config=cfg.execution.effort)


async def _build_session_context(
    resume_id: str | None,
    cli_overrides: list[str] | None,
    record_cassette_dir: Path | None = None,
    config_path: str | None = None,
    headless: bool = False,
    cli_secret_overrides: list[str] | None = None,
    *,
    mode_name: str | None = None,
    workflow_name: str | None = None,
    agent_name: str | None = None,
    effort: str | None = None,
    owner_lease: SessionOwnerLease | None = None,
    config: AgenthiccConfig | None = None,
) -> SessionContext:
    """Acquire the session owner before constructing any durable resources."""

    from agenthicc import STARTED_AT
    from agenthicc.runners.startup import ReadinessState, StartupCoordinator

    session_id = resume_id or (
        owner_lease.session_id if owner_lease is not None else create_session_id()
    )
    startup = StartupCoordinator(process_started_at=STARTED_AT)
    startup.begin("bootstrap")
    if not headless:
        startup.begin("time_to_interactive_input")
    try:
        startup.begin("owner_lease")
        if owner_lease is None:
            coordinator = SessionOpenCoordinator(_SESSIONS_DIR)
            owner_lease = (
                coordinator.acquire_existing(
                    session_id,
                    entrypoint="headless" if headless else "tui",
                )
                if resume_id
                else coordinator.acquire_new(
                    session_id,
                    entrypoint="headless" if headless else "tui",
                )
            )
        elif owner_lease.session_id != session_id:
            raise SessionStorageError("provided session owner does not match resume ID")
        startup.finish("owner_lease")
        startup.finish("bootstrap")
        startup.begin("session_context")
        context = await _build_session_context_impl(
            resume_id,
            cli_overrides,
            record_cassette_dir,
            config_path=config_path,
            headless=headless,
            cli_secret_overrides=cli_secret_overrides,
            mode_name=mode_name,
            workflow_name=workflow_name,
            agent_name=agent_name,
            effort=effort,
            owner_lease=owner_lease,
            startup=startup,
            config=config,
        )
        startup.finish("session_context")
        return context
    except BaseException as exc:
        owner_report = startup.report("owner_lease")
        if owner_report.state.value == "loading":
            startup.finish(
                "owner_lease",
                ReadinessState.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
        bootstrap_report = startup.report("bootstrap")
        if bootstrap_report.state.value == "loading":
            startup.finish(
                "bootstrap",
                ReadinessState.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
        for phase in ("session_context", "time_to_interactive_input"):
            report = startup.report(phase)
            if report.state.value == "loading":
                startup.finish(
                    phase,
                    ReadinessState.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
        if owner_lease is not None:
            owner_lease.release()
        raise


async def _build_session_context_impl(
    resume_id: str | None,
    cli_overrides: list[str] | None,
    record_cassette_dir: Path | None = None,
    config_path: str | None = None,
    headless: bool = False,
    cli_secret_overrides: list[str] | None = None,
    *,
    mode_name: str | None = None,
    workflow_name: str | None = None,
    agent_name: str | None = None,
    effort: str | None = None,
    owner_lease: SessionOwnerLease,
    startup: StartupCoordinator | None = None,
    config: AgenthiccConfig | None = None,
) -> SessionContext:
    """Construct all session-scoped singletons and return a SessionContext."""
    from agenthicc.runners.startup import ReadinessState, StartupCoordinator

    startup = startup or StartupCoordinator()
    from rich.console import Console

    from agenthicc.config import build_llm_config, load_config
    from agenthicc.kernel import (
        AppState as KAppState,
    )
    from agenthicc.kernel import (
        EventProcessor,
        SecurityPolicy,
        SystemSettings,
    )
    from agenthicc.kernel.processor import restore_from_log
    from agenthicc.kernel.reducer import root_reducer
    from agenthicc.runners.session_context import SessionContext
    from agenthicc.tui.conversation_store import AppState
    from agenthicc.tui.runtime import (
        CommandBus,
        ModeManager,
    )

    # ── session ID ────────────────────────────────────────────────────────────
    session_id = resume_id or owner_lease.session_id
    if session_id != owner_lease.session_id:
        raise SessionStorageError("session owner does not match session context")
    _SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

    # Configuration is the first session-owned decision.  All later
    # integrations consume this immutable-in-practice snapshot; loading it
    # before journals and registries also makes the readiness timeline honest.
    startup.begin("configuration")
    cfg = config or load_config(
        cli_overrides=cli_overrides or [],
        cli_secret_overrides=cli_secret_overrides or [],
        config_path=config_path,
    )
    # PRD-267: ``--effort`` > ``/effort`` > ``[execution] effort``.  The session
    # owns a copy of the configuration carrying the effective effort, so every
    # consumer of ``cfg.execution`` agrees and a snapshot shared with a later
    # session (an agents-hub hand-over) never inherits this session's value.
    effort_state = _session_effort(cfg, effort)
    cfg = replace(cfg, execution=replace(cfg.execution, effort=effort_state.resolution().value))
    startup.finish("configuration")

    # PRD-150: every client observes the same session projection.  The TUI
    # remains responsible for Rich/reactive presentation, while the service
    # owns the client-neutral snapshot and event cursor.
    startup.begin("session_service")
    startup.begin("session_index")
    from agenthicc.session_service import SessionService

    session_service = SessionService()
    await session_service.ensure_session(
        session_id,
        project_root=Path.cwd(),
        capabilities=frozenset({"read", "control", "workspace"}),
    )
    if session_service.store.index_dirty:
        startup.finish(
            "session_index",
            ReadinessState.DEGRADED,
            error="metadata index repair pending",
        )
    else:
        startup.finish("session_index")
    startup.finish("session_service")

    # ── cassette dir: <base>/<session_id>/ ───────────────────────────────────
    cassette_dir: Path | None = (
        record_cassette_dir / session_id if record_cassette_dir is not None else None
    )
    if cassette_dir is not None:
        await asyncio.to_thread(cassette_dir.mkdir, parents=True, exist_ok=True)

    # ── kernel ────────────────────────────────────────────────────────────────
    startup.begin("kernel_shell")
    startup.begin("selected_restore")
    log_path = str(_SESSIONS_DIR / f"{session_id}.jsonl")
    k_state = KAppState.create(
        settings=SystemSettings(event_log_path=log_path, snapshot_path=".agenthicc/snapshot.json"),
        policy=SecurityPolicy(),
    )
    if resume_id:
        # log_path already points to the kernel event log (sessions/<id>.jsonl).
        # get_session_log_path() returns the TUI conversation log
        # (sessions/<id>/conversation.jsonl) — a completely different file that
        # restore_from_log cannot parse, producing "skipping corrupt event log line".
        # A session with no kernel log yet restores to the initial state.
        k_state = await restore_from_log(log_path, k_state, root_reducer)
        touch_session(resume_id)
    else:
        register_session(session_id, os.getcwd(), "")
    startup.finish("kernel_shell")

    processor = EventProcessor(initial_state=k_state, persist=True)
    if resume_id:
        await session_service.import_kernel_log(session_id, log_path)
    kernel_event_queue = processor.subscribe_events()

    async def _project_kernel_events() -> None:
        while True:
            kernel_event = await kernel_event_queue.get()
            await session_service.publish_kernel_event(session_id, kernel_event)
            if not headless and kernel_event.event_type == "AuthoredPublished":
                summary = kernel_event.payload.get("summary")
                if isinstance(summary, str):
                    app_state.conversation.append_event(
                        "authored_published",
                        {"summary": summary},
                        event_id=kernel_event.event_id,
                    )
            if not headless and kernel_event.event_type == "AuthoredStagingChanged":
                count = kernel_event.payload.get("staged_sets")
                if type(count) is int and cfg.security.authored_extension_policy == "stage_only":
                    app_state.conversation.staged_authored_sets.set(count)

    kernel_projection_task = asyncio.create_task(
        _project_kernel_events(), name=f"session-kernel-projection-{session_id}"
    )

    # PRD-149: terminal subprocesses are owned by a session-scoped manager.
    # Keep their registry alongside the existing background-session store but
    # in a separate namespace so agent sessions and terminal handles cannot be
    # confused with one another.
    from agenthicc.background.settings import load_background_settings
    from agenthicc.background.terminals import TerminalManager

    background_settings = load_background_settings(
        config_path=config_path,
        overrides=tuple(cli_overrides or ()),
        cwd=Path.cwd(),
    )
    from agenthicc.background.inbox import BackgroundInteractionInbox
    from agenthicc.background.store import BackgroundStore

    background_root = background_settings.store_root
    session_service.set_background_inbox(
        BackgroundInteractionInbox(BackgroundStore(background_root))
    )
    # Reconcile a durable notification outbox even when this invocation is
    # not opening the agents hub; this recovers delivery after a restart.
    try:
        from agenthicc.background.store import BackgroundStore

        BackgroundStore(background_root).configure_notifications(background_settings.notifications)
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "background notification recovery unavailable (%s)", type(exc).__name__
        )
    terminal_root = background_root / "terminals" if background_root is not None else None
    terminal_manager = TerminalManager(
        session_id=session_id,
        cwd=Path.cwd(),
        store_root=terminal_root,
        enabled=(
            background_settings.enabled
            and background_settings.terminals_enabled
            and os.environ.get("AGENTHICC_DISABLE_BACKGROUND", "") != "1"
        ),
        max_terminals=background_settings.max_terminals,
        max_terminals_per_project=background_settings.max_terminals_per_project,
        max_output_bytes=background_settings.terminal_max_output_bytes,
        wall_timeout_s=background_settings.terminal_wall_timeout_s,
        cancel_grace_s=background_settings.terminal_cancel_grace_s,
        retention_days=background_settings.terminal_retention_days,
    )

    # PRD-108: configure shared HTTP client timeout from config before any tool runs.
    from agenthicc.tools.http import configure as _configure_http

    _configure_http(cfg.tools.http_timeout_s)
    from agenthicc.tools.http import HttpDestinationPolicy, configure_network_policy

    configure_network_policy(
        HttpDestinationPolicy(
            tuple(cfg.security.network_allow_list),
            allow_all=cfg.security.network_allow_all,
        )
    )
    from agenthicc.tools.exec.child import configure as _configure_exec

    _configure_exec(cfg.tools.exec)
    from agenthicc.tools.fs import configure_walk_limit

    configure_walk_limit(cfg.tools.max_fs_walks)

    _trust_the_terminal_size(os.environ, is_terminal=not headless and sys.stdout.isatty())
    console = Console(
        highlight=False,
        markup=True,
        # agenthicc never writes emoji shortcodes, and replacing them would
        # alter literal ``:name:`` text and load Rich's emoji table at startup.
        emoji=False,
        force_terminal=not headless,
        quiet=headless,
    )
    if not headless:
        _apply_startup_theme(console, cfg)
    llm_config_error: str | None = None
    llm_config: Callable[[], LLMConfig] | None
    try:
        # Resolve the selected profile immediately before constructing the
        # transport.  This keeps secrets out of durable session/workflow state
        # and re-reads rotated environment values on every resume.
        cfg.resolve_provider_profile(requires_tools=True)
        # ``session_id`` is the same validated identity later used by
        # SessionConversation.conversation_id.  Pass it at transport
        # construction so dynamic provider headers (for example
        # x-opencode-session) are stable across every turn and retry.
        llm_config = partial(build_llm_config, cfg.execution, conversation_id=session_id)
        if headless:
            # Headless callers report a configuration error before any turn.
            # Building the config imports lauren-ai, so the TUI builds it with
            # its agent runtime after the first frame instead (AGX-02).
            llm_config()
    except ValueError as exc:
        # Reported under the header as a notice (TUISession._show_welcome).
        llm_config_error = str(exc)
        llm_config = None

    model_label = f"{cfg.execution.provider}/{cfg.execution.effective_model()}"

    # ── reactive state ────────────────────────────────────────────────────────
    app_state = AppState.create()
    if not headless and cfg.security.authored_extension_policy == "stage_only":
        from agenthicc.plugins.authored import AuthoredArtifactStore

        try:
            staged = await asyncio.to_thread(AuthoredArtifactStore(Path.cwd()).staged_runs)
        except (OSError, ValueError):
            staged = ()
        app_state.conversation.staged_authored_sets.set(len(staged))
    app_state.conversation.model_name.set(model_label)
    app_state.conversation.plan_usage.set(cfg.execution.provider == "chatgpt")
    app_state.conversation.effort.set(effort_state.resolution().value)
    app_state.conversation.session_id.set(session_id)
    app_state.conversation.current_directory.set(str(Path.cwd()))
    app_state.ui.set(cfg.ui)

    session_log = SessionEventLog(session_id)
    pending_question_waits: dict[str, dict[str, object]] = {}
    if resume_id:
        from agenthicc.tui.runtime.session_log import load_pending_question_waits

        pending_question_waits = load_pending_question_waits(session_id)
    app_state.conversation.on_event(session_log.append)

    def _project_conversation_event(event: object) -> None:
        """Project TUI events without making the reactive store authoritative."""

        try:
            kind = getattr(event, "kind", "")
            payload = getattr(event, "payload", {})
            if not isinstance(kind, str) or not isinstance(payload, dict):
                return
            turn_id = payload.get("turn_id") if isinstance(payload.get("turn_id"), str) else None
            task = asyncio.create_task(
                session_service.publish(
                    session_id,
                    source="tui",
                    kind=kind,
                    payload=payload,
                    turn_id=turn_id,
                )
            )

            def _consume_projection_error(done: asyncio.Task[object]) -> None:
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(_consume_projection_error)
        except RuntimeError:
            # Construction-time events can occur before an event loop owns the
            # adapter. The kernel/session journal remains authoritative then.
            return

    app_state.conversation.on_event(_project_conversation_event)

    # ── runtime services ──────────────────────────────────────────────────────
    command_bus = CommandBus()

    from agenthicc.tools.approval import ApprovalService, InteractiveApprovals

    approval_svc: InteractiveApprovals = ApprovalService(
        app_state,
        question_timeout_s=cfg.tools.question_timeout_s,
        question_wait_records=pending_question_waits,
    )
    if cassette_dir is not None:
        from agenthicc.testing.recording_approval import RecordingApprovalService

        approval_svc = RecordingApprovalService(approval_svc, cassette_dir / "approvals.jsonl")

    # ── workflow + agents registries ──────────────────────────────────────────
    startup.begin("workflow_registry")
    from agenthicc.workflows.registry import build_workflow_registry

    load_external = headless or resume_id is not None or workflow_name is not None
    if load_external:
        from agenthicc.plugins.authored import AuthoredArtifactStore

        await asyncio.to_thread(AuthoredArtifactStore.recover_workspace, Path.cwd())

    workflow_registry = build_workflow_registry(
        project_dir=Path(".agenthicc"),
        user_dir=Path.home() / ".agenthicc",
        # Explicit workflow selection, resume recovery, and headless turns
        # need external implementations before the context is returned.
        load_external=load_external,
    )
    initial_workflow: str | None = None
    if workflow_name is not None:
        requested_workflow = workflow_name.strip()
        if not requested_workflow:
            raise ValueError("Workflow name must not be empty.")
        workflow_cls = workflow_registry.get(requested_workflow)
        if workflow_cls is None:
            available = ", ".join(sorted(workflow_registry.names())) or "none"
            raise ValueError(f"Unknown workflow {requested_workflow!r}. Available: {available}")
        initial_workflow = workflow_cls.name
    startup.finish("workflow_registry")

    startup.begin("agent_registry")
    from agenthicc.agents.registry import build_agents_registry

    agents_registry = build_agents_registry(
        project_dir=Path(".agenthicc"),
        user_dir=Path.home() / ".agenthicc",
        load_external=load_external,
    )
    startup.finish("agent_registry")

    # ── mode manager ──────────────────────────────────────────────────────────
    mode_manager = ModeManager(
        app_state=app_state,
        default_map=workflow_registry.mode_default_map(),
        available_map=workflow_registry.mode_available_map(),
    )
    # Safe is the default posture for every new session. Resume migrates legacy
    # names (Auto/Guard/etc.) through the canonical registry before the callback
    # is installed, so the persisted value is never overwritten prematurely.
    mode_manager.set_by_name("Safe")
    persisted_mode: str | None = None
    if mode_name is not None:
        requested_mode = mode_name.strip()
        selected_mode = mode_manager.set_by_name(requested_mode)
        if selected_mode is None:
            raise ValueError(
                f"Unknown mode {requested_mode!r}. Choose one of: "
                f"{', '.join(mode_manager.registry.selectable_names())}."
            )
    elif resume_id:
        persisted_mode = load_session_mode(resume_id)
        if persisted_mode is not None and mode_manager.set_by_name(persisted_mode) is None:
            raise ValueError(
                f"Cannot resume session {resume_id!r}: unknown persisted mode "
                f"{persisted_mode!r}. Choose one of: "
                f"{', '.join(mode_manager.registry.selectable_names())}."
            )

    def _persist_mode(mode: object) -> None:
        name = getattr(mode, "name", "")
        if isinstance(name, str) and not mode_manager.registry.is_internal(name):
            update_session_mode(session_id, name)

    mode_manager.set_change_callback(_persist_mode)
    if mode_name is not None:
        # Explicit invocation state wins over the persisted mode and is itself
        # persisted canonically for future --continue/--resume invocations.
        update_session_mode(session_id, mode_manager.active_name)
    elif resume_id and persisted_mode is not None:
        # Persist the canonical spelling after a successful alias migration;
        # future resumes never need to carry the legacy identity forward.
        update_session_mode(session_id, mode_manager.active_name)

    # AGX-09: the primary agent. ``--agent`` wins, then the agent the resumed
    # session last used, then the project's default. User and project
    # definitions load after the first frame, so the name is checked then.
    from agenthicc.agents.selection import DEFAULT_AGENT, initial_agent, project_default

    if agent_name:
        # An explicit choice is checked now, against every definition.
        checked = (
            agents_registry
            if load_external
            else build_agents_registry(
                project_dir=Path(".agenthicc"), user_dir=Path.home() / ".agenthicc"
            )
        )
        agent_name = initial_agent(
            checked, requested=agent_name, persisted=None, project_root=Path.cwd()
        )
    app_state.agent.set(
        agent_name
        or (load_session_agent(resume_id) if resume_id else None)
        or project_default(Path.cwd())
        or DEFAULT_AGENT
    )
    app_state.agent.subscribe(lambda: update_session_agent(session_id, app_state.agent()))
    if agent_name:
        update_session_agent(session_id, agent_name)

    # PRD-168: construct one immutable scope for the entire parent session.
    # Every direct turn, workflow phase, mention resolver, and command receives
    # this policy through SessionContext/WorkflowConfig; agent turns bind it
    # task-locally for legacy tool wrappers without leaking across sessions.
    from agenthicc.tools.workspace_access import (
        WorkspaceAccessPolicy,
        WorkspaceScope,
    )

    startup.begin("workspace_policy")
    workspace_scope = WorkspaceScope.create(
        Path.cwd(),
        allowed_paths=cfg.security.allowed_paths,
    )
    workspace_access = WorkspaceAccessPolicy(
        workspace_scope,
        mode_provider=app_state.active_mode,
        approval_service=approval_svc,
    )
    startup.finish("workspace_policy")

    # ── skills / plugins ─────────────────────────────────────────────────────
    # A fresh interactive session can render its shell before executing any
    # project extension code. Resume, explicit workflow selection, and
    # headless execution retain eager discovery because their requested
    # operation needs the complete extension contract before returning.
    defer_extensions = not headless and resume_id is None and workflow_name is None
    from agenthicc.plugins.discovery import PluginToolSet
    from agenthicc.subagents.types import DEFAULT_REGISTRY

    subagent_registry = DEFAULT_REGISTRY.copy()
    if not defer_extensions:
        startup.begin("extensions")
    if defer_extensions:
        skills: dict[str, SkillDef] = {}
        project_plugins = PluginToolSet()
        project_commands: list[Command] = []
        command_plugin_names: set[str] = set()
    else:
        discovered_extensions = _discover_extensions_sync(
            cfg,
            subagent_registry=subagent_registry,
        )
        subagent_registry = discovered_extensions.subagent_registry
        skills = discovered_extensions.skills
        project_plugins = discovered_extensions.project_plugins
        project_commands = discovered_extensions.project_commands
        command_plugin_names = {
            name
            for command in project_commands
            if isinstance(name := getattr(command, "name", None), str)
        }
        if discovered_extensions.installed_skills:
            console.print(
                f"[dim]Installed {discovered_extensions.installed_skills} default skill(s).[/dim]",
                markup=True,
            )
        for diagnostic in discovered_extensions.diagnostics:
            if getattr(diagnostic, "severity", "info") != "info":
                console.print(f"[yellow]Skill discovery: {diagnostic}[/yellow]", markup=True)
        if project_plugins.all_tools:
            from agenthicc.plugins.discovery import warn_conflicts

            warn_conflicts(project_plugins)
            console.print(
                f"[dim]Loaded {len(project_plugins.all_tools)} project tool(s) from .agenthicc/tools/[/dim]"
            )

    # ── MCP (PRD-172) ─────────────────────────────────────────────────────────
    # One manager is shared by normal turns, workflows, subagents, headless
    # callers, and the TUI. ``mcp_registry`` remains an intentional compatibility
    # alias because older runner code consumes its ``all_tools`` method.
    mcp_manager = None
    mcp_registry = None
    if cfg.tools.mcp_servers:
        from agenthicc.memory.journal import journal_path_for
        from agenthicc.tools.mcp_content import configure_artifact_root
        from agenthicc.tools.mcp_manager import (
            McpRequiredServerError,
            McpSessionManager,
        )

        configure_artifact_root(journal_path_for(session_id).parent / "mcp-artifacts")
        from agenthicc.tools.sandbox import NetworkGuard

        try:
            mcp_manager = McpSessionManager(
                (),
                event_processor=processor,
                conversation_store=app_state.conversation,
                workspace_root=Path.cwd(),
                network_guard=(
                    NetworkGuard(cfg.security.network_allow_list)
                    if cfg.security.network_allow_list
                    else None
                ),
            )
            for mcp_config in cfg.tools.mcp_servers:
                # Keep malformed optional entries visible in `/mcp` while
                # allowing valid servers to start. Required entries still
                # participate in the manager's fail-closed startup contract.
                mcp_manager.register_server(mcp_config, allow_invalid=True)
            mcp_registry = mcp_manager
            if headless:
                startup.begin("mcp")
                await mcp_manager.start_all(raise_required=True)
                startup.finish("mcp")
            else:
                startup.start_background(
                    "mcp",
                    lambda: mcp_manager.start_all(raise_required=True),
                    degrade_on_error=True,
                )
        except McpRequiredServerError:
            if mcp_manager is not None:
                await mcp_manager.shutdown()
            raise
        except Exception as exc:  # noqa: BLE001
            # Optional MCP failures are isolated and remain visible through
            # the manager when possible; a missing optional dependency must not
            # prevent a normal agenthicc session from starting.
            log.warning("MCP startup unavailable: %s", exc)

    from agenthicc.mentions.cache import MentionCache

    mention_cache = MentionCache()

    startup.begin("memory")
    # PRD-129 Phase 2: durable conversation journal.  session_memory is a
    # JournaledShortTermMemory — every transition is fsync'd to a per-session
    # append-only journal, and on resume (session_id == resume_id) the journal
    # is folded straight back into memory.  This supersedes the old SQLite
    # memory-snapshot durability (which only checkpointed at turn boundaries).
    # AGX-02: the TUI folds the journal on a worker thread after the first
    # frame (TUISession._start_agent_runtime); headless callers need the
    # restored memory before they return.
    from agenthicc.runners.session_conversation import SessionConversation

    session_conversation = SessionConversation.open_deferred(
        session_id,
        max_tokens=cfg.execution.effective_usable_budget,
    )
    if headless:
        startup.begin("provider_journal_restore")
        try:
            session_conversation.load_memory()
        except BaseException as exc:
            startup.finish(
                "provider_journal_restore",
                ReadinessState.FAILED,
                error=f"{type(exc).__name__}: {exc}",
            )
            session_conversation.close()
            raise
        startup.finish("provider_journal_restore")

    # One browser manager and one opaque browser context per stable session
    # conversation.  Both the backend module and its tool closures are lazy so
    # creating a TUI never imports optional browser code.
    browser_manager: _LazyBrowserSession | None
    browser_tools: Iterable[object]
    if cfg.tools.browser_backend in {"playwright", "cloakbrowser"}:
        browser_settings = (
            cfg.tools.playwright
            if cfg.tools.browser_backend == "playwright"
            else cfg.tools.cloakbrowser
        )
        browser_manager = _LazyBrowserSession(
            cfg.tools.browser_backend,
            browser_settings,
            session_conversation.conversation_id,
            Path.cwd(),
            startup,
        )
        browser_tools = _LazyBrowserTools(cfg.tools.browser_backend, browser_manager, startup)
    else:
        browser_manager = None
        browser_tools = ()

    # COMM-05: the agent may message the other live sessions of this project, through the
    # store its background workers use. The context builds the messenger on first use; this
    # is only whether background sessions are on, so the first prompt imports nothing new.
    background_enabled = (
        background_settings.enabled and os.environ.get("AGENTHICC_DISABLE_BACKGROUND", "") != "1"
    )

    from agenthicc.runners.usage_ledger import UsageLedger

    def _legacy_token_events() -> Iterator[object]:
        """Defer the legacy log scan until the ledger actually needs it."""
        yield from SessionEventLog.load(session_id, kinds={"tokens"})

    usage_ledger = UsageLedger.open(
        session_id,
        journal=session_conversation.journal,
        legacy_token_events=_legacy_token_events(),
        conversation_id=session_conversation.conversation_id,
    )
    usage_ledger.bind_conversation_store(app_state.conversation)

    # PRD-132 L1: install the durable, freshness-validated workspace file cache so
    # read_file resolves unchanged files from a per-project store instead of disk.
    if cfg.execution.file_cache:
        from agenthicc.tools.fs.file_cache import (
            WorkspaceFileCache,
            configure_file_cache,
        )

        configure_file_cache(WorkspaceFileCache(Path(".agenthicc") / "cache" / "file-cache.db"))

    # ── three-tier memory (PRD-101) ───────────────────────────────────────────
    from agenthicc.memory.layers import (
        GlobalMemoryLayer,
        ProjectMemoryLayer,
        SessionMemoryLayer,
    )
    from agenthicc.memory.router import MemoryRouter

    _project_memory = ProjectMemoryLayer(Path(".agenthicc") / "memory" / "project.db")
    _global_memory = GlobalMemoryLayer()
    _session_layer = SessionMemoryLayer()
    _memory_router = MemoryRouter(
        session_layer=_session_layer,
        project_layer=_project_memory,
        global_layer=_global_memory,
    )
    _semantic_index = _LazySemanticIndex(startup)
    startup.finish("memory")

    # ── command registry + trigger registry ──────────────────────────────────
    from agenthicc.commands import build_builtin_registry
    from agenthicc.tui.trigger import TriggerManager
    from agenthicc.tui.triggers.at_mention import AtMentionTrigger
    from agenthicc.tui.triggers.slash_command import (
        SkillTrigger,
        SlashCommandTrigger,
    )

    cmd_registry = build_builtin_registry()
    for command in project_commands:
        try:
            cmd_registry.register(command)
        except Exception:  # noqa: BLE001
            log.warning("Command plugin %r could not be registered", command.name, exc_info=True)
    if project_commands:
        console.print(
            f"[dim]Loaded {len(project_commands)} project command(s) from .agenthicc/commands/[/dim]"
        )

    if not defer_extensions:
        startup.finish("extensions")

    from agenthicc.runners.reload import _skill_commands

    _skill_commands(cmd_registry, skills)

    trigger_registry = TriggerManager()
    from agenthicc.tui.input.command_usage import CommandUsage

    # TUX-05: one per-project usage record ranks both pickers and the palette.
    command_usage = CommandUsage(Path.cwd())
    trigger_registry.register(AtMentionTrigger(agents=agents_registry.subagents))
    from agenthicc.commands.command import CompletionContext

    # PRD-266: what a completer that needs the session may read. The trigger exists
    # before the context does, so it reaches the context through this reference, and
    # the model catalog is built by the context the first time one is asked for.
    session_ref: list[SessionContext] = []

    def _completion_context() -> CompletionContext:
        return CompletionContext(config=cfg, model_catalog=lambda: session_ref[0].model_catalog)

    trigger_registry.register(
        SlashCommandTrigger(
            cmd_registry,
            workflow_registry,
            usage=command_usage,
            keymap=app_state.keymap,
            completion_context=_completion_context,
        )
    )
    trigger_registry.register(SkillTrigger(cmd_registry, usage=command_usage))

    # ── agent runner ──────────────────────────────────────────────────────────
    agent_runner = _build_agent_runner(
        llm_config,
        cassette_dir=cassette_dir,
        startup=startup,
    )

    # ── resume: restore previous context ─────────────────────────────────────
    # PRD-129 Phase 2: prior context is restored by folding the durable journal
    # at construction time (session_id == resume_id), so no explicit load is
    # needed here — only the visual marker.
    #
    # PRD-129 Phase 3: if the prior session died mid-turn (a turn_started with no
    # turn_completed), build a ResumePlan so the session can re-drive that turn
    # from where it left off — replaying already-completed tools.
    pending_resume = None
    if resume_id:
        from rich.rule import Rule

        console.print(Rule(f"[dim]resumed session {session_id[:12]}[/dim]"))
        await asyncio.to_thread(session_conversation.journal.recover_interrupted_subagent_pools)
        from agenthicc.runners.run_coordinator import RunCoordinator

        _incomplete = RunCoordinator.detect_incomplete_turn(session_conversation.journal)
        if _incomplete is not None:
            from agenthicc.subagents.delivery import WAKE_TURN_PREFIX

            if _incomplete.turn_id.startswith(WAKE_TURN_PREFIX):
                session_conversation.journal.turn_aborted(
                    _incomplete.turn_id, reason="interrupted_subagent_wake"
                )
            else:
                pending_resume = RunCoordinator.build_resume_plan(
                    session_conversation.journal, _incomplete
                )
    startup.finish("selected_restore")

    session_context = SessionContext(
        processor=processor,
        app_state=app_state,
        session_log=session_log,
        approval_svc=approval_svc,
        mode_manager=mode_manager,
        command_bus=command_bus,
        workflow_registry=workflow_registry,
        agents_registry=agents_registry,
        subagent_registry=subagent_registry,
        cmd_registry=cmd_registry,
        trigger_registry=trigger_registry,
        agent_runner=cast("AgentRunnerBase", agent_runner),
        session_conversation=session_conversation,
        mention_cache=mention_cache,
        skills=skills,
        project_plugins=project_plugins,
        mcp_registry=mcp_registry,
        terminal_manager=terminal_manager,
        cfg=cfg,
        session_id=session_id,
        model_label=model_label,
        llm_config_error=llm_config_error,
        config_path=config_path,
        mcp_manager=mcp_manager,
        console=console,
        memory_router=_memory_router,
        semantic_index=cast("SemanticIndex", _semantic_index),
        pending_resume=pending_resume,
        command_plugin_names=tuple(command_plugin_names),
        session_service=session_service,
        kernel_projection_task=kernel_projection_task,
        usage_ledger=usage_ledger,
        browser_manager=cast("BrowserSessionManager | None", browser_manager),
        browser_tools=cast("Iterable[ToolLike]", browser_tools),
        background_enabled=background_enabled,
        background_store_root=background_root,
        effort=effort_state,
        cfg_overrides=tuple(cli_overrides or ()),
        cfg_secret_overrides=tuple(cli_secret_overrides or ()),
        initial_workflow=initial_workflow,
        workspace_scope=workspace_scope,
        workspace_access=workspace_access,
        resumed=bool(resume_id),
        owner_lease=owner_lease,
        startup=startup,
    )
    session_ref.append(session_context)
    return session_context


@dataclass(frozen=True)
class SessionSwitch:
    """Where a session that ended goes next (AGX-05 §5.2).

    ``attach`` continues a background agent in the foreground and
    ``open_saved`` resumes a saved session; when that session ends, the
    *origin* session reopens. ``hub`` follows ``/background``: the agents hub
    opens with the new background agent selected. ``directory`` (TUX-03) starts
    a new session in the directory *target*; the origin does not reopen.
    ``fork`` (TUX-09's ``/rewind``) continues in the session forked from the
    origin, in the same directory; the origin is kept but does not reopen.
    """

    action: Literal["attach", "open_saved", "hub", "directory", "fork"]
    target: str
    origin: str
    origin_cwd: str


# ── TUISession ────────────────────────────────────────────────────────────────


class WorkflowStackBridge:
    """Commit foreground stack changes to the kernel and project its state."""

    def __init__(self, context: SessionContext) -> None:
        self._context = context
        self._announced: dict[str, WorkflowFrame] = {}
        context.processor.add_sink(self._project_event)

    def _project_event(self, event: Event) -> None:
        if event.event_type not in {
            "workflow_frame_pushed",
            "workflow_frame_state_changed",
            "workflow_frame_returned",
        }:
            return
        self._project()

    def _project(self) -> None:
        from agenthicc.runners.workflow_stack import (
            FrameOrigin,
            WorkflowFrameStatus,
            WorkflowFrameSummary,
        )

        context = self._context
        active = {frame.frame_id for frame in context.workflow_stack.frames}
        kernel = context.processor.get_state()
        rows = tuple(
            WorkflowFrameSummary(
                frame.frame_id,
                frame.workflow_name,
                frame.run_id,
                frame.depth,
                cast("WorkflowFrameStatus", frame.status),
                frame.phase,
                cast("FrameOrigin", frame.origin),
            )
            for frame in kernel.workflow_frames
            if frame.frame_id in active and frame.status in {"running", "paused", "suspended"}
        )
        context.app_state.conversation.workflow_stack.set(rows)

    def sync(self) -> None:
        from agenthicc.kernel import Event
        from agenthicc.runners.workflow_stack import workflow_digest

        context = self._context
        frames = context.workflow_stack.frames
        persisted = {
            frame.frame_id: frame for frame in context.processor.get_state().workflow_frames
        }
        pushed = {
            frame.parent_frame_id
            for frame in frames
            if frame.frame_id not in self._announced and frame.frame_id not in persisted
        }
        for frame in frames:
            announced = self._announced.get(frame.frame_id) or persisted.get(frame.frame_id)
            if announced is None:
                context.processor.emit_nowait(
                    Event.create(
                        "workflow_frame_pushed",
                        {
                            "frame_id": frame.frame_id,
                            "parent_frame_id": frame.parent_frame_id,
                            "workflow_name": frame.workflow_name,
                            "run_id": frame.run_id,
                            "origin": frame.origin,
                            "depth": frame.depth,
                            "intent_digest": workflow_digest(frame.intent),
                            "status": frame.status,
                            "phase": frame.phase,
                        },
                    )
                )
            elif (
                (announced.run_id, announced.workflow_name, announced.phase)
                != (frame.run_id, frame.workflow_name, frame.phase)
                or (announced.parent_frame_id, announced.depth)
                != (frame.parent_frame_id, frame.depth)
                or (announced.status != frame.status and frame.frame_id not in pushed)
            ):
                context.processor.emit_nowait(
                    Event.create(
                        "workflow_frame_state_changed",
                        {
                            "frame_id": frame.frame_id,
                            "workflow_name": frame.workflow_name,
                            "run_id": frame.run_id,
                            "status": frame.status,
                            "phase": frame.phase,
                            "parent_frame_id": frame.parent_frame_id,
                            "depth": frame.depth,
                        },
                    )
                )
        self._announced = {frame.frame_id: frame for frame in frames}
        self._project()

    def record_return(self, delivery: WorkflowDelivery) -> None:
        from agenthicc.kernel import Event
        from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
        from agenthicc.runners.workflow_stack import workflow_digest

        context = self._context
        WorkflowCheckpointStore(context.session_id).save_return(delivery)
        result = delivery.result
        context.processor.emit_nowait(
            Event.create(
                "workflow_frame_returned",
                {
                    "frame_id": result.frame_id,
                    "status": result.status,
                    "summary_digest": workflow_digest(result.summary),
                    "artifact_names": [artifact.name for artifact in result.artifacts],
                },
            )
        )
        self._announced = {frame.frame_id: frame for frame in context.workflow_stack.frames}

    def find_pending_return(self) -> WorkflowDelivery | None:
        """Reconcile the return packet, event log, and accepted conversation turns."""
        from agenthicc.kernel import Event
        from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
        from agenthicc.runners.workflow_stack import workflow_digest
        from agenthicc.workflows.checkpoint import CheckpointValidationError

        context = self._context
        conversation = context.session_conversation
        if conversation is None:
            return None
        candidates = tuple(
            frame
            for frame in context.processor.get_state().workflow_frames
            if frame.parent_frame_id is not None and frame.run_id and not frame.delivered
        )
        if not candidates:
            return None
        store = WorkflowCheckpointStore(context.session_id)
        for frame in reversed(candidates):
            delivery = store.load_return(frame.run_id)
            if delivery is None:
                if frame.summary_digest:
                    raise CheckpointValidationError(
                        "The recorded workflow return packet is missing."
                    )
                continue
            result = delivery.result
            if (
                frame.return_key != delivery.key
                or result.frame_id != frame.frame_id
                or result.workflow_name != frame.workflow_name
                or (
                    frame.summary_digest
                    and (
                        frame.summary_digest != workflow_digest(result.summary)
                        or frame.status != result.status
                        or frame.artifact_names != tuple(item.name for item in result.artifacts)
                    )
                )
            ):
                raise CheckpointValidationError(
                    "The workflow return packet differs from the event log."
                )
            if not frame.summary_digest:
                self.record_return(delivery)
            if conversation.journal.has_started_turn(delivery.key):
                context.processor.emit_nowait(
                    Event.create("workflow_return_delivered", {"return_key": delivery.key})
                )
                continue
            return delivery
        return None

    def return_parent_run_id(self, delivery: WorkflowDelivery) -> str | None:
        """Find the phased caller, if this return has a caller checkpoint."""
        from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore

        checkpoint = WorkflowCheckpointStore(self._context.session_id).load(delivery.child_run_id)
        return checkpoint.parent_run_id if checkpoint is not None else None

    def restore_direct_parent(self, delivery: WorkflowDelivery) -> None:
        """Recover the base frame used by a return to an ordinary turn."""
        context = self._context
        stack = context.workflow_stack
        parent = next(
            (
                frame
                for frame in context.processor.get_state().workflow_frames
                if frame.frame_id == delivery.parent_frame_id
            ),
            None,
        )
        if parent is None or parent.depth:
            raise ValueError("The saved workflow return has no recoverable caller.")
        stack.restore_frames(
            (
                replace(
                    stack.base,
                    frame_id=parent.frame_id,
                    workflow_name=parent.workflow_name,
                    run_id="",
                    definition=None,
                    status="running",
                    phase=None,
                    awaiting_child=False,
                ),
            )
        )
        self.sync()


class TUISession:
    """All TUI session behaviour — methods correspond to the former nested closures."""

    #: The active workflow run; set through ``_workflow_handle`` (see below).
    _workflow_handle_value: WorkflowRunHandle | None = None
    _subagent_notices: JournalNoticeSource | None = None
    #: ``/bg`` arrived while a tool ran: hand off at the next tool boundary.
    _handoff_pending: bool = False
    #: A successful hand-off to say once the turn it cancelled has finished unwinding.
    _backgrounded: tuple[str, str] | None = None
    #: The pre-flight finding that stops prompts from being sent (TUX-03).
    _credential_issue: PreflightIssue | None = None
    #: This session's place in the tip rotation (TUX-03).
    _tip_index: int = 0
    #: Opens the transcript view; built on first use (TUX-09).
    _transcript: TranscriptController | None = None
    _hosted_view: HostedView | None = None
    #: The phase pools that were still running when the person paused the run
    #: with Esc. The run resumes itself once the last of them finishes; a run
    #: paused with no pool running, stopped, or paused by a failure never does.
    _pause_awaits_pools: frozenset[str] = frozenset()
    #: Why the next resume happens, when nobody asked for it; shown on its row.
    _resume_cause: str = ""

    @property
    def _workflow_handle(self) -> WorkflowRunHandle | None:
        return self._workflow_handle_value

    @_workflow_handle.setter
    def _workflow_handle(self, handle: WorkflowRunHandle | None) -> None:
        """Track *handle* and let its phase changes drive the status line.

        Every runner reports its phase through the handle; only some also
        publish ``AppState.workflow_run``. Listening here shows the running
        workflow and phase for all of them (operator request; TUX-02).
        """
        self._workflow_handle_value = handle
        if handle is not None:
            handle.on_change = self._publish_workflow_progress

    def _announce_unsaved_workflow_state(self, handle: WorkflowRunHandle) -> None:
        """Say in the transcript that a paused run resumes from an earlier state (PRD-279).

        A checkpoint write failed while the run paused, and the handle went
        back to the last one saved. The line is durable and written once per
        failure: the event ID carries the run and its error revision.
        """
        diagnostic = handle.checkpoint_diagnostic
        if not diagnostic or handle.lifecycle != "paused":
            return
        self._ctx.app_state.conversation.append_event(
            "error",
            {
                "message": (
                    f"{handle.workflow_name}: {diagnostic} "
                    f"/workflow resume {handle.run_id} continues from there."
                )
            },
            event_id=f"workflow-checkpoint-unsaved:{handle.run_id}:{handle.error_revision}",
        )

    def _announce_workflow_lifecycle(self, handle: WorkflowRunHandle) -> None:
        """Print one row for a pause, a resume and a cancelled run; mark a stop on the activity (UXR-04).

        ``handle.take_lifecycle_change`` reports each change once, however often
        the handle announces. Every stop (a failure, a phase that gave up, a
        cancelled turn) tells the activity, whose closing row then reads
        ``Stopped after``. A failure already has its own row saying why; a turn
        cancelled with Ctrl+C has only ``cancelled``, so it gets a row that says
        the run is saved and how to continue.
        """
        from agenthicc.runners.workflow_recovery import run_id_ref
        from agenthicc.workflows.phase_lifecycle import attempt_budget_restored_text, attempt_text

        change = handle.take_lifecycle_change()
        if change is None:
            return
        before, after = change
        conv = self._ctx.app_state.conversation
        attempt = (
            f" ({attempt_text(handle.phase_attempt, handle.phase_attempt_limit)})"
            if handle.phase_attempt and handle.phase_attempt_limit
            else ""
        )
        phase = self._workflow_phase_label(handle)
        self._pause_awaits_pools = frozenset()
        if handle.stopped:
            conv.mark_activity_stopped()
            if handle.pause_reason != "user_cancelled":
                return
            marker = "stopped"
            text = (
                f"{handle.workflow_name} stopped at {phase}{attempt}. "
                f"Send a message to continue, or /workflow resume {run_id_ref(handle.run_id)}."
            )
        elif after == "paused" and handle.pause_reason == "escape":
            marker = "paused"
            self._pause_awaits_pools = self._live_phase_pools(handle.run_id)
            if self._pause_awaits_pools:
                continuation = (
                    "It resumes when its subagents finish; /workflow resume continues it now."
                )
            elif self._phase_delivery_paused():
                continuation = "Use /workflow resume to continue."
            else:
                continuation = "Send a message to continue, or /workflow resume."
            text = f"{handle.workflow_name} paused at {phase}{attempt}. {continuation}"
        elif (
            after == "resuming"
            and before in {"paused", "pausing"}
            and handle.pause_reason != "workflow_call"
        ):
            marker = "resumed"
            text = f"{handle.workflow_name} resumed at {phase}"
            if self._resume_cause:
                text += f" after {self._resume_cause}"
                self._resume_cause = ""
            if handle.attempt_budget_restored:
                text += f"; {attempt_budget_restored_text(handle.phase_attempt_limit)}"
            else:
                text += attempt
        else:
            return
        conv.append_event(
            "system",
            {
                "text": text,
                "severity": "info",
                "marker": marker,
                "workflow": handle.workflow_name,
                "phase": handle.current_phase or "",
                "attempt": handle.phase_attempt,
                "attempt_limit": handle.phase_attempt_limit,
            },
            event_id=f"workflow-{marker}:{handle.run_id}:{handle.lifecycle_changes}",
        )

    @staticmethod
    def _workflow_phase_label(handle: WorkflowRunHandle) -> str:
        """The phase as the status line writes it (``Clarify``), or a stand-in."""
        from agenthicc.tui.workspace.components import workflow_phase_title

        return workflow_phase_title(handle.current_phase or "") or "its current phase"

    def _publish_workflow_progress(self, handle: WorkflowRunHandle) -> None:
        """Mirror *handle*'s workflow, phase and lifecycle into presentation state."""
        import dataclasses as _dc

        from agenthicc.workflows.plugin import WorkflowProgress, WorkflowRun

        self._announce_unsaved_workflow_state(handle)
        self._announce_workflow_lifecycle(handle)
        app_state = self._ctx.app_state
        progress = WorkflowProgress(
            run_id=handle.run_id,
            state=_workflow_progress_state(handle),
            attempt=handle.phase_attempt,
            attempt_limit=handle.phase_attempt_limit,
        )
        if app_state.workflow_progress() != progress:
            app_state.workflow_progress.set(progress)
        lifecycle = handle.lifecycle
        status = {
            "running": "running",
            "resuming": "running",
            "pausing": "running",
            "paused": "paused",
            "complete": "complete",
            "discarded": "complete",
            "failed": "failed",
        }.get(lifecycle, "running")
        phase = handle.current_phase
        stack = self._ctx.workflow_stack
        if stack.top.workflow_name == handle.workflow_name:
            stack.attach_run(handle.run_id, phase)
            self._project_workflow_stack()
        names = handle.topology_phase_names or (
            tuple(handle.workflow.phase_names()) if handle.workflow is not None else ()
        )
        total = max(len(names), handle.phase_index + 1)
        current = app_state.workflow_run()
        if isinstance(current, WorkflowRun) and current.run_id == handle.run_id:
            updated = _dc.replace(
                current,
                workflow_name=handle.workflow_name,
                current_phase=phase if phase is not None else current.current_phase,
                current_phase_index=handle.phase_index,
                total_phases=total,
                status=status,
            )
        else:
            if phase is None:
                return
            updated = WorkflowRun(
                run_id=handle.run_id,
                workflow_name=handle.workflow_name,
                intent=handle.original_intent,
                current_phase=phase,
                current_phase_index=handle.phase_index,
                total_phases=total,
                status=status,
            )
        if updated != current:
            app_state.workflow_run.set(updated)

    def __init__(
        self,
        ctx: SessionContext,
        workspace: Workspace,
        input_session: UnifiedInputSession,
    ) -> None:
        self._ctx = ctx
        self._workspace = workspace
        self._input_session = input_session
        #: Typed ask_user answers, navigable with ↑/↓ in the next answer.
        self._answer_history: list[str] = []

        # Mutable session state
        self._pending_skill_body: list[str] = []
        # Messages typed during a turn; the composer shows, edits and removes
        # them through the same queue (TUX-04 §2.6).
        self._msg_queue: MessageQueue = ctx.app_state.conversation.queue
        self._agent_task: asyncio.Task[object] | None = None
        # TUX-05: a model chosen while a turn runs, applied when it ends.
        self._pending_model: ModelChoice | None = None
        self._deferred_startup_task: asyncio.Task[object] | None = None
        self._last_submitted_text: str = ""
        # Foreground /background handoff state (agenthicc.background.integration).
        self._background_intent: str = ""
        self._background_handoff_state: str = "idle"
        # A switch to another agent chosen in the agents hub (AGX-05 §5.2).
        self._switch: SessionSwitch | None = None
        # The agents hub's store and executor, kept from its first opening to
        # the end of the session so reopening it costs no setup.
        self._agents_service: AgentsService | None = None
        self._agents_settings: BackgroundSettings | None = None
        self._attention_lease: TUIAttentionLease | None = None
        self._attention_task: asyncio.Task[None] | None = None
        # TUX-10: notifications for an away user, and the window title and progress.
        self._notification_sink: NotificationSink | None = None
        self._turn_notifier: TurnNotifier | None = None
        self._presence: TerminalPresence | None = None
        self._background_prepared_supervisor: BackgroundSupervisor | None = None
        self._background_prepared_session_id: str | None = None
        self._turn_count: int = 0
        self._pending_replay_id: str | None = None
        self._workflow_mode_unsub = ctx.app_state.active_mode.subscribe(self._refresh_workflow_mode)
        if not ctx.resumed:
            self._project_workflow_stack()
        self._workflow_handle = None
        self._suspended_workflow_handles: dict[str, WorkflowRunHandle] = {}
        # Commands that run in the background (for example /compact).
        self._tasks = SupervisedTasks("tui session")
        # PRD-266: a model-list fetch runs as one of this session's supervised tasks
        # (closed with it), and the open picker is re-queried when one finishes.
        ctx.model_catalog_schedule = lambda coro: self._tasks.start(coro, name="model-catalog")
        ctx.model_catalog_updated = lambda: self._input_session.refresh_picker()
        self._subagent_notices = None
        self._phase_subagents: PhaseSubagentHost | None = None
        self._subagent_reconciler: asyncio.Task[None] | None = None
        self._subagent_input_listeners: set[Callable[[TurnInputReason], None]] = set()
        self._msg_queue.items.subscribe(self._notify_subagent_turn_input)
        self._subagent_scheduler_context = contextvars.copy_context()
        self._subagent_hint_ids: set[str] = set()
        #: Terminals whose end has already woken the session, so a burst of status
        #: updates for one terminal wakes it once.
        self._terminals_hinted: set[str] = set()
        self._subagent_wake_recoveries = 0
        self._subagent_wake_active = False
        self._subagent_resume_pending = ctx.resumed
        from agenthicc.runners.workflow_recovery import WorkflowRecoveryCoordinator

        self._workflow_recovery = WorkflowRecoveryCoordinator(ctx.session_id)
        self._workflow_recovery_records: dict[str, WorkflowRecoveryRecord] = {}
        self._workflow_recovery_errors: dict[str, WorkflowRecoveryRecord] = {}
        self._workflow_recovery_parents: set[str] = set()
        self._workflow_owner_prefix = f"tui:{os.getpid()}:{uuid.uuid4().hex[:12]}"
        terminal_manager = ctx.terminal_manager
        if terminal_manager is not None:
            self._terminal_unsub = terminal_manager.changed.subscribe(self._sync_terminal_status)
        else:
            self._terminal_unsub = lambda: None

        from agenthicc.commands import CommandDispatcher
        from agenthicc.runners.loop_scheduler import LoopManager, LoopStore
        from agenthicc.workflows.config import WorkflowConfig

        self._cmd_dispatcher = CommandDispatcher(ctx.cmd_registry)
        self._loop_manager = LoopManager(
            session_id=ctx.session_id,
            settings=ctx.cfg.loops,
            store=LoopStore(_SESSIONS_DIR, ctx.session_id),
            is_idle=self._loop_is_idle,
            dispatch=self._dispatch_loop_iteration,
            event_sink=self._record_loop_event,
            payload_validator=self._validate_loop_payload,
        )
        # Built once per session; completed_turns is updated per run via replace().
        self._wf_config_base = WorkflowConfig(
            conv_store=ctx.app_state.conversation,
            app_state=ctx.app_state,
            processor=ctx.processor,
            agent_runner=ctx.agent_runner,
            approval_svc=ctx.approval_svc,
            cfg=ctx.cfg,
            skills=ctx.reload.skills,
            tool_surface=ctx.reload.tools,
            reload_service=ctx.reload,
            mcp_registry=ctx.mcp_registry,
            mention_cache=ctx.mention_cache,
            agents_registry=ctx.agents_registry,
            subagent_registry=ctx.subagent_registry,
            memory_router=ctx.memory_router,
            semantic_index=ctx.semantic_index,
            # Each run binds the session memory when it starts; the journal is
            # folded only after the first frame (AGX-02).
            conversation_id=ctx.session_id,
            usage_ledger=ctx.usage_ledger,
            browser_manager=ctx.browser_manager,
            browser_tools=ctx.browser_tools,
            workspace_scope=ctx.workspace_scope,
            workspace_access=ctx.workspace_access,
            startup=ctx.startup,
            next_queued_message=self._next_queued_message,
            live_effort=self._live_effort,
        )
        # Loads the conversation memory and provider after the first frame;
        # input that needs them is queued until it finishes (AGX-02).
        self._runtime_pending = False
        self._runtime_task: asyncio.Task[object] | None = None
        self._account_task: asyncio.Task[None] | None = None
        self._ad_task: asyncio.Task[None] | None = None
        self._sync_terminal_status()

    # ── internal helpers ──────────────────────────────────────────────────────

    def _set_pending_skill(self, body: str) -> None:
        self._pending_skill_body.clear()
        self._pending_skill_body.append(body)

    def _tool_history_state(self) -> ToolHistoryRecoveryState | None:
        """Read the session conversation's redacted provider-readiness state."""
        from agenthicc.runners.session_conversation import (
            SessionConversation,
        )

        conversation = self._ctx.session_conversation
        return (
            conversation.tool_history_recovery
            if isinstance(conversation, SessionConversation)
            else None
        )

    def _tool_history_blocked(self) -> bool:
        state = self._tool_history_state()
        return state is not None and not state.provider_ready

    def _notify_tool_history_recovery(self) -> None:
        """Keep an unready session inspectable and show the safe repair action."""
        state = self._tool_history_state()
        if state is None or state.provider_ready:
            return
        summary = (
            ", ".join(code[:64] for code in state.issue_codes[:4]) or "history validation failed"
        )
        if state.status == "journal_corrupt":
            message = (
                "⚠ Session history is preserved and can be inspected, but agent/workflow "
                f"requests are blocked ({summary}). Automatic repair is disabled because "
                "the journal tail may contain skipped records; preserve the journal and "
                "restore only from a known-good backup."
            )
        else:
            message = (
                "⚠ Session history is preserved and can be inspected, but agent/workflow "
                f"requests are blocked ({summary}). Run /history repair to retry safe local repair."
            )
        self._ctx.app_state.conversation.notify_transient(message)

    def _repair_session_history(
        self,
        *,
        success_message: str = (
            "✓ Conversation history is provider-ready. Resume the saved workflow explicitly if needed."
        ),
    ) -> ToolHistoryRecoveryState:
        """Retry deterministic local repair without sending a provider request."""
        conversation = self._ctx.session_conversation
        if conversation is None:
            raise RuntimeError("session conversation recovery is unavailable")
        state = conversation.retry_tool_history_recovery()
        self._publish_session_readiness()
        if state.provider_ready:
            self._ctx.app_state.conversation.notify_transient(success_message)
        else:
            self._notify_tool_history_recovery()
        return state

    def _publish_session_readiness(self) -> None:
        """Publish only bounded recovery readiness, never transcript contents."""
        state = self._tool_history_state()
        if state is None:
            provider_status = "unknown"
            provider_ready: bool | None = None
        else:
            provider_status = state.status
            provider_ready = state.provider_ready

        candidates = self._workflow_recovery_records
        errors = self._workflow_recovery_errors
        if candidates:
            workflow_status = "resumable"
            workflow_resumable: bool | None = True
        elif errors:
            workflow_status = "blocked"
            workflow_resumable = False
        else:
            workflow_status = "none"
            workflow_resumable = False
        self._publish_session_event(
            "session_readiness_changed",
            {
                "session_viewable": True,
                "provider_history_status": provider_status,
                "provider_history_ready": provider_ready,
                "workflow_recovery_status": workflow_status,
                "workflow_resumable": workflow_resumable,
            },
        )

    def _loop_is_idle(self) -> bool:
        """Return whether a loop may enqueue one normal user turn."""

        task = self._agent_task
        if task is not None and not task.done():
            return False
        if self._runtime_loading():
            return False
        return self._ctx.app_state.pending_approval() is None

    def _record_loop_event(self, kind: str, payload: dict[str, object]) -> None:
        """Project scheduler lifecycle events through the normal transcript log."""

        self._ctx.app_state.conversation.append_event(kind, payload)
        manager = vars(self).get("_loop_manager")
        from agenthicc.runners.loop_scheduler import LoopLifecycle, LoopManager

        if isinstance(manager, LoopManager):
            status = manager.status_text()
            record = manager.record
            terminal = record is not None and record.state in {
                LoopLifecycle.STOPPED,
                LoopLifecycle.EXPIRED,
                LoopLifecycle.FAILED,
            }
            self._ctx.app_state.conversation.loop_status.set(
                None if status == "No active loop." or terminal else status
            )

    def _validate_loop_payload(self, payload: str, kind: object) -> str | None:
        """Validate scheduled command payloads without executing them."""

        del kind
        # A loop is background use of the plan (PRD-268 section 6.8).
        from agenthicc.runners.preflight import background_use_refusal

        refusal = background_use_refusal(self._ctx.cfg)
        if refusal:
            return f"Cannot schedule a loop. {refusal}"
        if not payload.startswith("/"):
            return None
        command_name = payload.split(None, 1)[0]
        if command_name == "/loop":
            return "A loop payload cannot schedule another loop."
        command = self._ctx.cmd_registry.get(command_name)
        if command is None:
            return f"Unknown scheduled command {command_name!r}. Use /help to inspect commands."
        if command_name in {"/workflow", "/compact"}:
            return f"Scheduled command {command_name} is not supported by /loop."
        return None

    async def _dispatch_loop_iteration(self, record: object) -> None:
        """Submit one loop payload through ``handle_send`` and await its turn."""

        from agenthicc.runners.loop_scheduler import LoopRecord
        from agenthicc.tui.runtime.commands import SendMessageCommand

        if not isinstance(record, LoopRecord):
            raise TypeError("loop dispatch received an invalid record")
        if not self._loop_is_idle():
            raise RuntimeError("session became busy before loop dispatch")
        # The provider may have changed (/model) since the loop was created or rehydrated.
        from agenthicc.runners.preflight import background_use_refusal

        refusal = background_use_refusal(self._ctx.cfg)
        if refusal:
            raise RuntimeError(refusal)
        await self.handle_send(SendMessageCommand(text=record.payload, source="loop"))
        task = self._agent_task
        if task is not None and not task.done():
            await asyncio.shield(task)

    def _set_pending_replay(self, session_id: str) -> None:
        self._pending_replay_id = session_id

    def _project_workflow_stack(self) -> None:
        self._ctx.workflow_bridge.sync()

    def _refresh_workflow_mode(self) -> None:
        from agenthicc.subagents.policy import SubagentExecutionPolicy

        ctx = self._ctx
        stack = ctx.workflow_stack
        if stack.depth:
            return
        handle = self._workflow_handle
        if handle is not None and handle.lifecycle in {"running", "resuming", "pausing"}:
            return
        policy = SubagentExecutionPolicy.from_app_state(
            ctx.app_state, workspace_scope_identity=stack.base.policy.workspace_scope_identity
        )
        assert policy is not None
        stack.refresh_mode(ctx.app_state.active_mode().default_workflow, policy)
        self._project_workflow_stack()

    def _select_base_workflow(self, name: str | None) -> None:
        stack = self._ctx.workflow_stack
        if name is None:
            stack.clear_base()
        else:
            stack.set_base(name)
        self._project_workflow_stack()

    def _schedule_workflow_turn(
        self,
        text: str,
        client_id: str,
        *,
        key: str | None = None,
        wake_ids: frozenset[str] = frozenset(),
    ) -> None:
        turn_id = key or f"turn_{uuid.uuid4().hex}"
        payload: dict[str, object] = {"text": text, "client_id": client_id}
        if key is not None:
            payload["idempotency_key"] = key
        self._publish_session_event("turn_queued", payload, turn_id=turn_id)
        self._activate_streaming_input()
        turn = (
            self.agent_task_body("", turn_id=turn_id, wake_ids=wake_ids)
            if wake_ids
            else self.agent_task_body(text, turn_id=turn_id)
        )
        self._agent_task = asyncio.create_task(turn, name=client_id)

    def _start_workflow_call(self, name: str, intent: str) -> None:
        from agenthicc.runners.workflow_stack import WorkflowCall

        ctx = self._ctx
        conv = ctx.app_state.conversation
        if self._agent_task is not None and not self._agent_task.done():
            conv.notify_transient("Finish the active turn before calling another workflow.")
            return
        if self._workflow_handle is not None and self._workflow_handle.lifecycle in {
            "paused",
            "pausing",
        }:
            conv.notify_transient("Resume or abandon the paused workflow first.")
            return
        if self._tool_history_blocked():
            self._notify_tool_history_recovery()
            return
        definition = ctx.workflow_registry.get(name)
        if definition is None:
            conv.notify_transient(f"Unknown workflow: {name!r}")
            return
        self._launch_workflow_call(
            WorkflowCall(definition, intent, "user", definition.invocation.reentrant)
        )

    def _launch_workflow_call(self, call: WorkflowCall) -> bool:
        from agenthicc.runners.workflow_stack import WorkflowStackError

        try:
            frame = self._ctx.workflow_stack.push(call)
        except WorkflowStackError as exc:
            frame_id = self._ctx.workflow_stack.top.frame_id
            parked = self._suspended_workflow_handles.pop(frame_id, None)
            if parked is not None:
                self._workflow_handle = parked
                self._pause_workflow_child()
            self._ctx.app_state.conversation.notify_transient(str(exc))
            return False
        self._project_workflow_stack()
        self._ctx.app_state.conversation.append_event(
            "workflow_frame",
            {
                "name": frame.workflow_name,
                "action": "entered",
                "origin": frame.origin,
                "text": frame.intent[:240],
            },
        )
        self._schedule_workflow_turn(frame.intent, "workflow-call")
        return True

    def _make_workflow_tools(self) -> WorkflowToolScope:
        from agenthicc.runners.workflow_execution import WorkflowWorkerRuntime
        from agenthicc.workflows.stack_tools import WorkflowToolScope

        ctx = self._ctx
        return WorkflowToolScope(
            ctx.workflow_stack,
            ctx.workflow_registry,
            ctx.cfg,
            active_mode=ctx.app_state.active_mode,
            approval=ctx.approval_svc,
            headless=False,
            worker_runtime=WorkflowWorkerRuntime(self._wf_config_base, ctx.authored),
            catalog=ctx.capability_catalog,
        )

    def _suspend_workflow_for_child(self) -> None:
        handle = self._workflow_handle
        assert handle is not None
        workflow = handle.workflow
        if workflow is None:
            raise ValueError("This workflow has no loaded definition to resume.")
        handle.suspend_for_child()
        stack = self._ctx.workflow_stack
        stack.park_current_run(workflow)
        self._suspended_workflow_handles[stack.top.frame_id] = handle
        self._workflow_handle = None

    async def _finish_workflow_frame(
        self, outcome: object, definition: type[WorkflowPlugin]
    ) -> None:
        from agenthicc.runners.workflow_stack import WorkflowDelivery, workflow_return

        stack = self._ctx.workflow_stack
        handle = self._workflow_handle
        child = stack.top
        publishes = bool(definition.invocation.publishes)
        if handle is None or (
            handle.lifecycle != "complete" and not (publishes and handle.lifecycle == "failed")
        ):
            self._pause_workflow_child()
            return
        status: Literal["completed", "failed"] = (
            "completed" if handle.lifecycle == "complete" else "failed"
        )
        result_context = outcome if outcome is not None else handle.context
        if not stack.depth:
            if publishes:
                if status == "completed":
                    result = workflow_return(
                        child, result_context, self._ctx.app_state.workflow_run()
                    )
                    await self._ctx.authored.publish_return(
                        result, result_context, definition, self._ctx.workflow_registry
                    )
                self._select_base_workflow(None)
            elif child.awaiting_child:
                stack.resume_parked_run()
                self._project_workflow_stack()
            return
        result = workflow_return(
            child, result_context, self._ctx.app_state.workflow_run(), status=status
        )
        summary = result.summary
        parent = stack.complete(child.frame_id, result)
        self._workflow_handle = None
        if status == "completed":
            result = await self._ctx.authored.publish_return(
                result, result_context, definition, self._ctx.workflow_registry
            )
        delivery = WorkflowDelivery(parent.frame_id, child.run_id, result)
        self._ctx.workflow_bridge.record_return(delivery)
        await self._ctx.processor.flush_events()
        self._ctx.app_state.conversation.append_event(
            "workflow_frame",
            {"name": child.workflow_name, "action": "returned", "text": summary},
        )
        stack.queue_return(delivery)

    def _pause_workflow_child(self) -> None:
        stack = self._ctx.workflow_stack
        if stack.depth and stack.top.status == "running":
            stack.pause(stack.top.frame_id)
            self._project_workflow_stack()
            self._ctx.app_state.conversation.notify_transient(
                f"Workflow {stack.top.workflow_name!r} paused. Use /workflow resume or "
                "/workflow return --abandon."
            )

    def _live_workflow_pools(self, handle: WorkflowRunHandle) -> tuple[asyncio.Task[object], ...]:
        source = self._subagent_notices
        if source is None:
            return ()
        return tuple(
            pool.task
            for pool in source.registry.handles()
            if pool.phase_owner is not None
            and pool.phase_owner.run_id == handle.run_id
            and not pool.task.done()
        )

    def _after_workflow_pools_settle(
        self, handle: WorkflowRunHandle, action: Callable[[], None]
    ) -> None:
        tasks = self._live_workflow_pools(handle)
        if not tasks:
            action()
            return

        async def settle() -> None:
            try:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                self._agent_task = None
            action()
            if self._agent_task is None:
                self.advance()

        self._agent_task = asyncio.create_task(settle(), name="settle-workflow-subagents")

    def _discard_paused_workflow(self, handle: WorkflowRunHandle) -> str | None:
        conv = self._ctx.app_state.conversation
        authoring_disposition: str | None = None
        if handle.workflow_name == "create_workflow":
            try:
                authoring_disposition = _restore_create_workflow_authoring(handle.context)
            except Exception as exc:  # noqa: BLE001
                conv.notify_transient(
                    f"⚠ Cannot reset create_workflow run {handle.run_id!r}; "
                    "the run remains paused because its canonical authoring "
                    f"transaction could not be restored: {type(exc).__name__}: {exc}"
                )
                return None
        authoring_notice = {
            "restored": "; original package and trust restored",
            "discarded": "; unfinished package discarded",
            "committed": "; published package retained",
        }.get(authoring_disposition or "", "")
        previous_lifecycle = handle.lifecycle
        previous_error = handle.last_error
        previous_pause_requested = handle.pause_requested
        handle.mark_terminal("discarded", error="reset by user")
        if handle.checkpoint_supported:
            try:
                handle.save_checkpoint(reason="reset")
            except Exception as exc:  # noqa: BLE001
                handle.lifecycle = previous_lifecycle
                handle.last_error = previous_error
                handle.pause_requested = previous_pause_requested
                self._release_workflow_claim(handle)
                conv.notify_transient(
                    f"⚠ Could not persist workflow reset; run remains paused"
                    f"{authoring_notice}: {exc}"
                )
                return None
            from agenthicc.kernel import Event

            self._ctx.processor.emit_nowait(
                Event.create(
                    "WorkflowRunDiscarded",
                    {
                        "run_id": handle.run_id,
                        "workflow_name": handle.workflow_name,
                    },
                )
            )
        self._release_workflow_claim(handle)
        self._workflow_recovery_records.pop(handle.run_id, None)
        self._workflow_recovery_errors.pop(handle.run_id, None)
        self._publish_session_event(
            "workflow_discarded",
            {"run_id": handle.run_id, "workflow": handle.workflow_name},
        )
        self._workflow_handle = None
        return authoring_notice

    def _abandon_workflow_child(self) -> None:
        from agenthicc.runners.workflow_stack import WorkflowDelivery

        stack = self._ctx.workflow_stack
        conv = self._ctx.app_state.conversation
        child = stack.top
        if not stack.depth or child.status != "paused":
            conv.notify_transient("Pause a called workflow before abandoning it.")
            return
        handle = self._workflow_handle

        def abandon() -> None:
            if handle is not None and self._discard_paused_workflow(handle) is None:
                return
            result = stack.abandon(child.frame_id)
            delivery = WorkflowDelivery(stack.top.frame_id, child.run_id, result)
            self._ctx.workflow_bridge.record_return(delivery)
            self._agent_task = asyncio.create_task(
                self._finish_workflow_abandonment(delivery), name="workflow-abandonment"
            )

        if handle is None:
            abandon()
        else:
            self._after_workflow_pools_settle(handle, abandon)

    async def _finish_workflow_abandonment(self, delivery: WorkflowDelivery) -> None:
        try:
            await self._ctx.processor.flush_events()
            self._ctx.app_state.conversation.append_event(
                "workflow_frame",
                {"name": delivery.result.workflow_name, "action": "abandoned"},
            )
            self._ctx.workflow_stack.queue_return(delivery)
        except OSError as exc:
            self._ctx.app_state.conversation.notify_transient(
                f"⚠ Could not record workflow abandonment: {exc}"
            )
        finally:
            self._agent_task = None
        self.advance()

    def _dispatch_workflow_resume(
        self,
        definition: type[WorkflowPlugin],
        handle: WorkflowRunHandle,
        context: object,
        *,
        provider_selection: ResumeProviderProfile,
        provider_runner: object,
        continuation: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        """Publish and schedule an already accepted resume transition.

        Callers must validate the checkpoint, acquire its claim, and durably
        persist ``resuming`` before reaching this boundary. Keeping selection
        here ensures every interactive resume path updates dispatch state and
        the footer projection before the runner task can yield.
        """
        stack = self._ctx.workflow_stack
        if stack.top.frame_id == handle.frame_id and stack.top.status == "paused":
            stack.resume(stack.top.frame_id)
            self._project_workflow_stack()
        if stack.depth:
            assert stack.top.frame_id == handle.frame_id
        else:
            self._select_base_workflow(handle.workflow_name)
        if continuation is not None and turn_id is not None:
            synthetic = turn_id.startswith("return:")
            payload: dict[str, object] = {
                "text": continuation,
                "client_id": "workflow-return" if synthetic else "tui",
            }
            if synthetic:
                payload["idempotency_key"] = turn_id
            self._publish_session_event("turn_queued", payload, turn_id=turn_id)
        self._publish_session_event(
            "workflow_resume_started",
            {
                "run_id": handle.run_id,
                "workflow": handle.workflow_name,
                "phase": handle.current_phase or "",
            },
        )
        self._activate_streaming_input()
        self._agent_task = asyncio.create_task(
            self._resume_workflow_task(
                definition,
                context,
                provider_selection=provider_selection,
                provider_runner=provider_runner,
                continuation=continuation,
                turn_id=turn_id,
            ),
            name=f"resume-workflow-{handle.run_id}",
        )

    def _activate_streaming_input(self) -> None:
        """Enable interruption before a newly created agent task can await.

        The activity state can render ``Thinking`` before the scheduled task
        gets its first event-loop slice.  Setting the mode at task ownership
        time closes that race, so an immediate ESC is handled as an interrupt.
        """
        from agenthicc.tui.input.unified_session import InputMode

        self._input_session.set_mode(InputMode.STREAMING)

    def _record_returned_workflow_result(self, result: object | None) -> None:
        """Project a typed runner failure before normal-return finalization.

        Several specialized runners intentionally return their context with a
        terminal ``FAILED`` enum after a bounded phase loop. Without this
        projection the session owner cannot distinguish that result from a
        successful normal return and may mark the handle complete. The
        durable failure decision still belongs to ``_finalize_returned_workflow``.
        """
        state_value = _optional_field(result, "state", "")
        state_name = _optional_field(state_value, "name", "")
        if not isinstance(state_name, str) or state_name.lower() not in {"failed", "failure"}:
            return
        workflow_run = self._ctx.app_state.workflow_run()
        if workflow_run is None:
            return
        import dataclasses as _dc

        if not _dc.is_dataclass(workflow_run):
            return
        handle = self._workflow_handle
        current_phase = _optional_field(handle, "current_phase")
        current_phase = current_phase if isinstance(current_phase, str) else None
        self._ctx.app_state.workflow_run.set(
            _dc.replace(
                workflow_run,
                status="failed",
                current_phase=current_phase,
            )
        )

    def _finalize_returned_workflow(self, outcome: object | None = None) -> None:
        """Close a custom workflow handle whose runner returned normally.

        Built-in runners explicitly mark their handle terminal. Downstream
        runners are allowed to focus on their own state machine, so the session
        owner supplies this final lifecycle boundary as a safety net. A normal
        return cannot leave a run looking active; otherwise the next request
        could accidentally reuse its run id and overwrite its checkpoint.
        """
        handle = self._workflow_handle
        workflow_run = self._ctx.app_state.workflow_run()
        if handle is not None and workflow_run is not None and workflow_run.run_id != handle.run_id:
            workflow_run = None
        context_value = outcome if outcome is not None else _optional_field(handle, "context")
        context_state = _optional_field(context_value, "state", "")
        returned_failed = str(_optional_field(context_state, "name", "")).lower() in {
            "failed",
            "failure",
        }
        if (
            handle is None
            or handle.lifecycle in {"complete", "discarded"}
            or (
                handle.lifecycle == "failed"
                and (workflow_run.status if workflow_run is not None else None) != "failed"
            )
        ):
            if handle is not None:
                self._release_workflow_claim(handle)
            return
        status = workflow_run.status if workflow_run is not None else None
        if status == "failed" or returned_failed:
            # A runner can convert a provider/phase exception into its typed
            # FAILED state and return normally. Keep a valid typed context
            # resumable; only the handle decides whether that is safe.
            context_error = (
                getattr(handle.context, "fail_reason", "") or "workflow returned unsuccessfully"
            )
            checkpoint = handle.finalize_failure(
                context_error, kind="phase_execution", recoverable=True
            )
            # PRD-274: a runner that returns FAILED wrote nothing to the transcript.
            # Say why it stopped, durably, as the raised path does.
            self._ctx.app_state.conversation.append_event(
                "error",
                {"message": self._workflow_stop_message(handle, context_error, checkpoint)},
                event_id=(
                    f"workflow-stop:{handle.run_id}:"
                    f"{checkpoint.revision if checkpoint is not None else 'failed'}"
                ),
            )
            if checkpoint is not None:
                if workflow_run is not None:
                    import dataclasses as _dc

                    if _dc.is_dataclass(workflow_run):
                        self._ctx.app_state.workflow_run.set(
                            _dc.replace(
                                workflow_run,
                                status="paused",
                                current_phase=handle.current_phase,
                            )
                        )
                self._ctx.app_state.conversation.notify_transient(
                    self._workflow_pause_notice(handle)
                )
                self._publish_session_event(
                    "workflow_paused_after_error",
                    {
                        "run_id": handle.run_id,
                        "workflow": handle.workflow_name,
                        "phase": handle.current_phase or "",
                        "failure_kind": handle.failure_kind or "phase_execution",
                        "revision": checkpoint.revision,
                    },
                )
                self._release_workflow_claim(handle)
                return
        else:
            handle.mark_terminal("complete")
            if handle.checkpoint_supported:
                try:
                    handle.save_checkpoint(reason="complete")
                except Exception as exc:  # noqa: BLE001
                    handle.checkpoint_supported = False
                    handle._save_failure_diagnostic(
                        error=f"completion checkpoint failed: {type(exc).__name__}",
                        kind="checkpoint_storage",
                    )
        self._release_workflow_claim(handle)

    @staticmethod
    def _workflow_stop_message(
        handle: WorkflowRunHandle, reason: str, checkpoint: object | None
    ) -> str:
        """Why a workflow stopped without raising, and how to continue (PRD-274)."""
        from agenthicc.background.terminals import redact_text
        from agenthicc.runners.workflow_recovery import run_id_ref

        phase = handle.current_phase or "the current phase"
        text = redact_text(reason, limit=600) or "the workflow returned unsuccessfully"
        message = f"{handle.workflow_name} stopped in phase '{phase}': {text.rstrip('.')}."
        if checkpoint is None:
            return f"{message} The run could not be saved, so it cannot be resumed."
        # One id, as the command takes it (UXR-04): `/workflow resume` accepts a prefix.
        ref = run_id_ref(handle.run_id)
        return f"{message} Run {ref} is saved. /workflow resume {ref} to try again."

    @staticmethod
    def _workflow_pause_notice(handle: WorkflowRunHandle) -> str:
        """The idle-row line for a run that stopped: where, why in a word, and the command.

        Says ``/workflow resume`` once, with the same run id the failure row
        names. No secrets: a provider is named only when the failure came from one.
        """
        from agenthicc.runners.workflow_recovery import run_id_ref
        from agenthicc.tui.workspace.components import workflow_phase_title

        model = _optional_field(handle, "failure_model")
        provider = _optional_field(handle, "failure_provider")
        status_code = _optional_field(handle, "failure_status_code")
        phase = workflow_phase_title(handle.current_phase or "") or "the current phase"
        ref = run_id_ref(handle.run_id)
        head = f"⚠ {handle.workflow_name} stopped at {phase}"
        # PRD-274: only a failure that came from a provider exception is described
        # as one. A phase that gave up carries no provider, model or status.
        if not (model or provider or status_code is not None):
            return f"{head}. /workflow resume {ref} continues it."
        if _optional_field(handle, "failure_retryable") is False:
            subject = "non-retryable provider error"
            details = ""
            if model:
                details = f" for model '{model}'"
            if provider:
                details += f" via {provider}"
            if status_code is not None:
                details += f" (HTTP {status_code})"
            subject += details
        else:
            subject = "an error"
        return (
            f"{head} after {subject}. Fix the provider/model configuration if needed, "
            f"then /workflow resume {ref}."
        )

    def _fail_workflow_run(
        self,
        error: str,
        *,
        kind: str = "workflow_error",
        recoverable: bool = True,
        error_event_id: str | None = None,
        announce: bool = True,
    ) -> None:
        """Publish and finalize a workflow failure that escaped its runner.

        A generated workflow can fail before ``run_phase()`` opens a
        ``ConversationStore`` turn (for example, while executing a lazy phase
        tool factory).  In that case ``close_turn(error=...)`` has no active
        turn to annotate, and the TUI otherwise appears to return to idle with
        no explanation.  Make the failure visible and ensure the failed handle
        cannot be accidentally reused by the next message.
        """
        conv = self._ctx.app_state.conversation
        if not announce:
            # The run is recorded as failed below, but nothing went wrong that the
            # user should read: close the turn without an error row.
            conv.close_turn()
        elif conv.is_turn_active:
            conv.close_turn(error=error)
        else:
            conv.append_event("error", {"message": error}, event_id=error_event_id)

        handle = self._workflow_handle
        if handle is None:
            workflow_run = self._ctx.app_state.workflow_run()
            if workflow_run is not None:
                import dataclasses as _dc

                if _dc.is_dataclass(workflow_run):
                    self._ctx.app_state.workflow_run.set(
                        _dc.replace(workflow_run, status="failed", current_phase=None)
                    )
            self._pause_workflow_child()
            return

        checkpoint = handle.finalize_failure(error, kind=kind, recoverable=recoverable)
        workflow_run = self._ctx.app_state.workflow_run()
        if workflow_run is not None:
            import dataclasses as _dc

            if _dc.is_dataclass(workflow_run):
                self._ctx.app_state.workflow_run.set(
                    _dc.replace(
                        workflow_run,
                        status="paused" if checkpoint is not None else "failed",
                        current_phase=handle.current_phase if checkpoint is not None else None,
                    )
                )
        if checkpoint is not None:
            if announce:
                self._ctx.app_state.conversation.notify_transient(
                    self._workflow_pause_notice(handle)
                )
            self._publish_session_event(
                "workflow_paused_after_error",
                {
                    "run_id": handle.run_id,
                    "workflow": handle.workflow_name,
                    "phase": handle.current_phase or "",
                    "failure_kind": handle.failure_kind or kind,
                    "revision": checkpoint.revision,
                },
            )
        else:
            self._publish_session_event(
                "workflow_failure_diagnostic",
                {
                    "run_id": handle.run_id,
                    "workflow": handle.workflow_name,
                    "phase": handle.current_phase or "",
                    "failure_kind": handle.failure_kind or kind,
                    "resumable": False,
                },
            )

        # A recoverably paused handle remains attached for same-process resume;
        # terminal/diagnostic-only runs must not be reused by the next message.
        if checkpoint is not None:
            # The durable error disposition is complete; a later resume must
            # reacquire the run lease just like a process-restart resume.
            self._release_workflow_claim(handle)
        elif handle.lifecycle in {"complete", "failed", "discarded"}:
            self._release_workflow_claim(handle)
            self._workflow_handle = None
        self._pause_workflow_child()

    def _restore_paused_workflow(self) -> None:
        """Discover recoverable workflow checkpoints for this session.

        Startup never claims or invokes a run.  It only validates checkpoints
        and attaches the sole valid candidate so `/workflow resume` can use the
        same path for Esc pauses and process-interrupted runs.
        """
        self._refresh_workflow_recovery_records()
        if not self._workflow_recovery_records and not self._workflow_recovery_errors:
            return

        candidates = self._workflow_recovery_candidates()
        self._publish_session_event(
            "workflow_recovery_available",
            {
                "count": len(candidates),
                "run_ids": [record.run_id for record in candidates],
                "invalid_run_ids": list(self._workflow_recovery_errors),
            },
        )
        if not candidates:
            for record in self._workflow_recovery_errors.values():
                self._ctx.app_state.conversation.notify_transient(
                    f"⚠ Workflow recovery unavailable for {record.run_id}: {record.display_error}"
                )
            return
        if len(candidates) != 1:
            # The footer wraps long notifications. Keep the complete IDs here
            # so an operator can copy an exact value into `/workflow resume`.
            choices = ", ".join(record.run_id for record in candidates[:5])
            suffix = " …" if len(candidates) > 5 else ""
            self._ctx.app_state.conversation.notification.set(
                f"{len(candidates)} workflows can be resumed ({choices}{suffix}). "
                "Use /workflow resume for the latest, or /workflow resume <run-id> for a specific run."
            )
            return

        record = candidates[0]
        try:
            self._workflow_handle = self._restore_workflow_record(record)
            checkpoint = record.checkpoint
            assert checkpoint is not None
            disposition = "interrupted" if record.interrupted else "paused"
            unsaved = f" {record.checkpoint_diagnostic}" if record.checkpoint_diagnostic else ""
            self._ctx.app_state.conversation.notification.set(
                f"Workflow '{checkpoint.workflow_name}' is {disposition} at "
                f"{checkpoint.current_phase or 'its saved state'}.{unsaved} "
                f"Use /workflow resume {record.run_id} to continue."
            )
        except Exception as exc:  # noqa: BLE001
            self._ctx.app_state.conversation.notify_transient(
                f"⚠ Cannot restore workflow '{record.run_id}': {type(exc).__name__}: {exc}"
            )

    async def _restore_pending_workflow_return(self) -> bool:
        ctx = self._ctx
        if not ctx.resumed or self._tool_history_blocked():
            return False
        bridge = ctx.workflow_bridge
        try:
            delivery = bridge.find_pending_return()
            if delivery is None:
                return False
            parent_run = bridge.return_parent_run_id(delivery)
            if parent_run is None:
                bridge.restore_direct_parent(delivery)
            else:
                record = self._workflow_recovery_records.get(parent_run)
                if record is None:
                    raise ValueError(f"Parent run {parent_run!r} is unavailable.")
                handle = self._restore_workflow_record(record)
                if handle.frame_id != delivery.parent_frame_id:
                    raise ValueError("The return points to a different caller frame.")
                self._suspended_workflow_handles[handle.frame_id] = handle
            await ctx.processor.flush_events()
        except (OSError, ValueError) as exc:
            ctx.app_state.conversation.notify_transient(f"⚠ Cannot restore workflow return: {exc}")
            return False
        ctx.workflow_stack.queue_return(delivery)
        self.advance()
        return True

    def _refresh_workflow_recovery_records(self) -> None:
        """Reload durable workflow records before an explicit resume lookup.

        Startup discovery is intentionally non-claiming, but it is only a
        snapshot. A workflow may have written its first checkpoint after the
        TUI was constructed, or another owner may have released a claim since
        the last lookup. Explicit resume commands therefore refresh from the
        checkpoint store before reporting ``run_not_found``.
        """
        conversation = self._ctx.session_conversation
        if conversation is None:
            return
        workspace_scope = self._ctx.workspace_scope
        workspace_root = str(workspace_scope.primary_root) if workspace_scope is not None else ""
        records = self._workflow_recovery.inspect(
            workflow_registry=self._ctx.workflow_registry,
            conversation=conversation,
            provider_profile=None,
            workspace_root=workspace_root,
            max_stack_depth=self._ctx.cfg.workflow_stack_max_depth,
        )
        self._workflow_recovery_records = {
            record.run_id: record for record in records if record.recoverable
        }
        self._workflow_recovery_errors = {
            record.run_id: record for record in records if not record.recoverable
        }
        self._workflow_recovery_parents = {
            record.checkpoint.parent_run_id
            for record in self._workflow_recovery_records.values()
            if record.checkpoint is not None and record.checkpoint.parent_run_id is not None
        }

    def _workflow_recovery_candidates(self) -> list[WorkflowRecoveryRecord]:
        return [
            record
            for run_id, record in self._workflow_recovery_records.items()
            if run_id not in self._workflow_recovery_parents
        ]

    def _list_workflow_runs(self) -> list[WorkflowRecoveryRecord]:
        """Return current recoverable runs in newest-checkpoint-first order."""
        self._refresh_workflow_recovery_records()
        records = self._workflow_recovery_candidates()
        return sorted(
            records,
            key=lambda record: (
                -self._workflow_record_activity_timestamp(record),
                -self._workflow_record_revision(record),
                record.run_id,
            ),
        )

    @staticmethod
    def _workflow_record_activity_timestamp(record: object) -> float:
        """Read latest-run ordering metadata with a test/plugin-safe fallback."""
        value = getattr(record, "activity_timestamp", None)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            checkpoint = getattr(record, "checkpoint", None)
            value = getattr(checkpoint, "updated_at", None)
            if value is None:
                value = getattr(checkpoint, "created_at", 0.0)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return 0.0
        timestamp = float(value)
        return timestamp if math.isfinite(timestamp) else 0.0

    @staticmethod
    def _workflow_record_revision(record: object) -> int:
        """Read the checkpoint revision for deterministic list ordering."""
        value = getattr(record, "checkpoint_revision", None)
        if not isinstance(value, int) or isinstance(value, bool):
            checkpoint = getattr(record, "checkpoint", None)
            value = getattr(checkpoint, "revision", 0)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    def _select_latest_workflow_record(self) -> WorkflowRecoveryRecord | None:
        """Select the newest durable recoverable run for omitted-ID resume."""
        conversation = self._ctx.session_conversation
        if conversation is None:
            return None
        workspace_scope = self._ctx.workspace_scope
        workspace_root = str(workspace_scope.primary_root) if workspace_scope is not None else ""
        return self._workflow_recovery.select_latest_for_resume(
            workflow_registry=self._ctx.workflow_registry,
            conversation=conversation,
            provider_profile=None,
            workspace_root=workspace_root,
            max_stack_depth=self._ctx.cfg.workflow_stack_max_depth,
        )

    def _resume_workflow_from_overlay(self, run_id: str) -> bool:
        """Resume a selected run through the canonical guarded resume path."""
        return self._handle_workflow_resume(run_id)

    def _known_workflow_run_ids(self) -> set[str]:
        """Return IDs currently known to this TUI, including an attached run."""
        known = set(self._workflow_recovery_records)
        known.update(self._workflow_recovery_errors)
        if self._workflow_handle is not None:
            known.add(self._workflow_handle.run_id)
        return known

    def _refuse_unresolvable_run_id(self, value: str) -> bool:
        """Say why *value* names no single run when it is an ambiguous or too short prefix.

        Returns True when the command was refused. Anything else (an exact id,
        a unique prefix, text that matches nothing) is left to the resolver and
        the ``run_not_found`` report.
        """
        from agenthicc.runners.workflow_recovery import RUN_ID_PREFIX_MIN, match_run_id

        requested = value.strip().strip("`'\"")
        match = match_run_id(requested, self._known_workflow_run_ids())
        conv = self._ctx.app_state.conversation
        if match.too_short:
            conv.notify_transient(
                f"⚠ Run id {requested!r} is too short: give at least {RUN_ID_PREFIX_MIN} characters."
            )
            return True
        if match.candidates:
            conv.notify_transient(
                f"⚠ Run id {requested!r} matches more than one run: "
                f"{', '.join(match.candidates[:8])}. Give more of the id."
            )
            return True
        return False

    def _resolve_workflow_run_id(self, value: str) -> str:
        """Resolve a user-copied workflow ID to one canonical stored ID.

        The exact ID always wins, then a unique prefix of at least
        ``RUN_ID_PREFIX_MIN`` characters (UXR-04; ``_refuse_unresolvable_run_id``
        refuses an ambiguous or too short one). For a unique match only, accept the owner
        token printed in a claim diagnostic and common terminal-font confusions
        (``O``/``0`` and ``l``/``1``). Ambiguous values remain unresolved so
        this convenience can never select the wrong workflow.
        """
        from agenthicc.runners.workflow_recovery import match_run_id

        requested = value.strip().strip("`'\"")
        known = self._known_workflow_run_ids()
        if requested in known:
            return requested
        prefix = match_run_id(requested, known)
        if prefix.run_id is not None:
            return prefix.run_id
        case_matches = [
            candidate for candidate in known if candidate.casefold() == requested.casefold()
        ]
        if len(case_matches) == 1:
            return case_matches[0]

        owner_tail = requested.rsplit(":", 1)[-1] if ":" in requested else ""
        aliases = [owner_tail] if owner_tail else []
        aliases.append(requested)
        visual_aliases = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"})
        for alias in aliases:
            normalized = alias.translate(visual_aliases).casefold()
            if normalized == alias.casefold():
                continue
            matches = [candidate for candidate in known if candidate.casefold() == normalized]
            if len(matches) == 1:
                return matches[0]
        return requested

    def _restore_workflow_record(self, record: WorkflowRecoveryRecord) -> WorkflowRunHandle:
        from agenthicc.runners.workflow_recovery import (
            linked_workflow_recovery,
            recovered_workflow_frames,
        )

        if record.run_id in self._workflow_recovery_parents:
            raise ValueError("Resume the waiting workflow's child first.")
        ctx = self._ctx
        chain = linked_workflow_recovery(
            tuple(self._workflow_recovery_records.values()),
            record,
            max_depth=ctx.cfg.workflow_stack_max_depth,
        )
        frames = recovered_workflow_frames(
            chain,
            ctx.workflow_stack,
            ctx.workflow_registry,
            ctx.processor.get_state().workflow_frames,
        )
        handles = tuple(
            self._rehydrate_workflow_record(item, claim=False) for item in chain.records
        )
        ctx.workflow_stack.restore_frames(frames)
        self._suspended_workflow_handles = {handle.frame_id: handle for handle in handles[:-1]}
        self._project_workflow_stack()
        if chain.missing_parent_run_id is not None:
            ctx.app_state.conversation.append_event(
                "system",
                {
                    "text": f"Parent run {chain.missing_parent_run_id!r} was not found. "
                    "The saved workflow is available as a base run."
                },
            )
        return handles[-1]

    def _rehydrate_workflow_record(
        self,
        record: WorkflowRecoveryRecord,
        *,
        claim: bool,
    ) -> WorkflowRunHandle:
        """Restore one validated record and optionally claim it for this TUI."""
        conversation = self._ctx.session_conversation
        if conversation is None or record.checkpoint is None:
            raise ValueError(record.display_error)
        workflow = self._ctx.workflow_registry.get(record.workflow_name)
        if workflow is None:
            raise ValueError(f"workflow {record.workflow_name!r} is not loaded")
        owner_id = f"{self._workflow_owner_prefix}:{record.run_id}" if claim else None
        return self._workflow_recovery.rehydrate(
            record,
            workflow=workflow,
            conversation=conversation,
            browser_manager=self._ctx.browser_manager,
            owner_id=owner_id,
        )

    def _release_workflow_claim(self, handle: WorkflowRunHandle | None) -> None:
        """Release a terminal run's durable lease without masking cleanup errors."""
        if handle is None:
            return
        try:
            handle.release_claim()
        except Exception as exc:  # noqa: BLE001 - terminal cleanup must not mask the result
            # A claim that was not released blocks the run's next owner: record it.
            record_advisory_failure(
                "tui_session.release_workflow_claim", exc, session_id=self._ctx.session_id
            )

    def _publish_session_event(
        self,
        kind: str,
        payload: dict[str, object] | None = None,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Send a TUI lifecycle event to the client-neutral projection."""

        service = self._ctx.session_service
        if service is None:
            return
        try:
            task = asyncio.create_task(
                service.publish(
                    self._ctx.session_id,
                    source="tui",
                    kind=kind,
                    payload=payload or {},
                    turn_id=turn_id,
                )
            )
        except RuntimeError:
            return

        def _consume_projection_error(done: asyncio.Task[object]) -> None:
            if not done.cancelled():
                done.exception()

        task.add_done_callback(_consume_projection_error)

    def _approval_overlay(self, req: ApprovalRequest) -> Overlay:
        """The overlay that answers *req*: a plan review, questions or a tool approval."""
        from agenthicc.tools.approval import InteractiveApprovals
        from agenthicc.tui.workspace.overlays.approval import ApprovalOverlay
        from agenthicc.tui.workspace.overlays.plan_approval import PlanApprovalOverlay
        from agenthicc.tui.workspace.overlays.questions import QuestionsOverlay

        approval_svc = self._ctx.approval_svc
        if not isinstance(approval_svc, InteractiveApprovals):
            raise TypeError("the TUI needs an approval service its overlays can answer")
        hide = self._workspace.overlays.hide
        answers = self._answer_context()
        settings = self._dialog_settings(answers)
        if req.kind == "plan_review":
            return PlanApprovalOverlay(req, approval_svc, hide, settings=settings)
        if req.kind == "questions":
            return QuestionsOverlay(req, approval_svc, hide, answers=answers, settings=settings)
        return ApprovalOverlay(
            req,
            approval_svc,
            hide,
            open_requester=lambda requester: self._open_requester_transcript(requester, req),
            settings=settings,
        )

    def _dialog_settings(self, answers: AnswerContext) -> DialogSettings:
        """The session's keymap, screen-reader setting, mode and workspace for a dialog (TUX-07)."""
        from agenthicc.tui.preferences import ui_settings
        from agenthicc.tui.workspace.dialog import DialogSettings as Settings

        app_state = self._ctx.app_state
        ui = ui_settings(app_state)
        workspace_access = self._ctx.workspace_access
        return Settings(
            keymap=app_state.keymap(),
            plain=ui is not None and ui.screen_reader,
            mode=app_state.active_mode().name,
            composer=answers.composer,
            workspace=workspace_access.scope if workspace_access is not None else None,
            redraw=answers.redraw,
            open_details=self.open_details,
        )

    def _answer_context(self) -> AnswerContext:
        """What an ask_user free-text answer can reach (AGI-05).

        The same pickers as the main composer, scoped to this session; ``/``
        commands run under the busy policy of the turn that is waiting; ``@``
        mentions resolve as they would in a message.
        """
        from agenthicc.tui.input.embedded import ComposerContext
        from agenthicc.tui.workspace.overlays.questions import AnswerContext

        ctx = self._ctx
        workspace_access = ctx.workspace_access
        cwd = (
            workspace_access.scope.primary_root
            if workspace_access is not None
            else Path(os.getcwd())
        )
        composer = ComposerContext(
            cwd=cwd,
            cfg=ctx.cfg,
            commands=ctx.cmd_registry,
            workflows=ctx.workflow_registry,
            keymap=ctx.app_state.keymap(),
            history=self._answer_history,
            session_id=str(ctx.session_id),
            mode_name=ctx.app_state.active_mode().name,
            terminal_hooks=self._embedded_terminal_hooks(),
        )

        def run_command(text: str) -> bool:
            decision = self._busy_decision(text)
            if not decision.command_name:
                return False  # not a command: "/etc/hosts" is an answer
            if decision.policy.value in {"immediate-read-only", "immediate-control"}:
                self._run_busy_immediate(text, decision)
            elif decision.policy.value == "reject":
                self._notify_busy_rejected(text, decision.reason)
            else:
                self._ctx.app_state.conversation.notification.set(
                    f"⛔ {decision.command_name} is not available while the agent waits for "
                    "your answer"
                )
            return True

        async def expand(text: str) -> str:
            from agenthicc.mentions.injector import InjectionConfig, build_context_prefix

            prefix, injected = await build_context_prefix(
                text,
                cwd=cwd,
                cfg=InjectionConfig(cwd=cwd, workspace_access=workspace_access),
                cache=ctx.mention_cache,
                current_turn=0,
            )
            if injected:
                ctx.app_state.conversation.append_event(
                    "mention_chips",
                    {"chips": [item.chip() for item in injected]},
                )
            return prefix + text if prefix else text

        return AnswerContext(
            composer=composer,
            run_command=run_command,
            expand=expand,
            redraw=self._workspace.overlays.request_redraw,
        )

    def _wire_approval_overlay(self) -> None:
        from agenthicc.tools.approval import InteractiveApprovals
        from agenthicc.tui.workspace.overlays.approval import ApprovalOverlay
        from agenthicc.tui.workspace.overlays.plan_approval import PlanApprovalOverlay
        from agenthicc.tui.workspace.overlays.questions import QuestionsOverlay

        workspace = self._workspace
        if not isinstance(self._ctx.approval_svc, InteractiveApprovals):
            raise TypeError("the TUI needs an approval service its overlays can answer")
        app_state = self._ctx.app_state

        def _on_approval_change() -> None:
            req = app_state.pending_approval()
            if req is not None:
                workspace.overlays.show(self._approval_overlay(req))
            elif isinstance(
                workspace.overlays.widget,
                (ApprovalOverlay, PlanApprovalOverlay, QuestionsOverlay),
            ):
                workspace.overlays.hide()

        app_state.pending_approval.subscribe(_on_approval_change)

    def _project_background_terminals(self, terminal_manager: TerminalManager) -> None:
        """Running background terminals become live rows with a blinking dot.

        A terminal that a running tool call owns is already shown by that
        call's own row, so only the ones running on their own are listed.
        """
        from agenthicc.tui.conversation_store import RunningTool
        from agenthicc.tui.tool_summary import command_summary

        conversation = self._ctx.app_state.conversation
        owned = {item.key for item in conversation.running_tools()}
        rows: list[RunningTool] = []
        for record in reversed(terminal_manager.list_records()):
            if not record.active or (record.tool_call_id and record.tool_call_id in owned):
                continue
            target = record.label or command_summary(record.command).target
            rows.append(
                RunningTool(
                    key=f"terminal:{record.terminal_id}",
                    operation="$",
                    target=target,
                    started_at=record.started_at or record.created_at,
                    background=True,
                )
            )
        if tuple(rows) != conversation.background_tools():
            conversation.background_tools.set(tuple(rows))

    def _sync_terminal_status(self) -> None:
        """Project the current terminal wait into the reactive status bar."""

        terminal_manager = self._ctx.terminal_manager
        if terminal_manager is None:
            return
        snapshot = terminal_manager.wait_snapshot()
        conversation = self._ctx.app_state.conversation
        self._project_background_terminals(terminal_manager)
        self._project_foreground_commands(terminal_manager)
        self._hint_finished_terminals(terminal_manager)
        if snapshot is None:
            conversation.clear_terminal_wait()
            redraw = getattr(self._workspace, "_redraw", None)
            if callable(redraw):
                redraw()
            return
        elapsed_value = snapshot.get("elapsed_s", 0.0)
        count_value = snapshot.get("running_count", 0)
        conversation.set_terminal_wait(
            terminal_id=str(snapshot["terminal_id"]),
            label=str(snapshot["label"]),
            elapsed_s=float(elapsed_value) if isinstance(elapsed_value, (int, float)) else 0.0,
            running_count=int(count_value) if isinstance(count_value, int) else 0,
        )
        redraw = getattr(self._workspace, "_redraw", None)
        if callable(redraw):
            redraw()

    async def _watch_agent_definitions(self) -> None:
        """Apply trusted definition edits from the next turn onward (AGX-09 §5.4)."""
        from agenthicc.agents.registry import build_agents_registry
        from agenthicc.background.watch import FileWatcher

        watcher = FileWatcher(fallback_interval_s=1.0)
        watcher.watch_directory("project-agents", Path(".agenthicc") / "agents")
        watcher.watch_directory("user-agents", Path.home() / ".agenthicc" / "agents")
        try:
            # The initial deferred scan and this watcher must not race to publish
            # registries; later scans use the current registry as their last-good snapshot.
            initial = self._deferred_startup_task
            if initial is not None:
                await asyncio.gather(initial, return_exceptions=True)
            while True:
                changes = await watcher.wait(None)
                if not ({"project-agents", "user-agents"} & changes.keys()):
                    continue
                await asyncio.sleep(0.15)
                refreshed = await asyncio.to_thread(
                    build_agents_registry,
                    project_dir=Path(".agenthicc"),
                    user_dir=Path.home() / ".agenthicc",
                    load_external=True,
                    previous=self._ctx.agents_registry,
                )
                self._ctx.agents_registry.replace_with(refreshed)
                _check_session_agent(self._ctx)
        finally:
            watcher.close()

    def _start_deferred_startup(self) -> None:
        """Start optional discovery only after the first Live frame exists."""
        from agenthicc.runners.startup import ReadinessState

        startup = self._ctx.startup
        if startup is None or startup.report("extensions").state is not ReadinessState.NOT_STARTED:
            return

        async def load() -> object:
            from agenthicc.plugins.authored import AuthoredArtifactStore

            await asyncio.to_thread(AuthoredArtifactStore.recover_workspace, Path.cwd())
            discovery, workflow_registry = await asyncio.gather(
                asyncio.to_thread(
                    _discover_extensions_sync,
                    self._ctx.cfg,
                    subagent_registry=self._ctx.subagent_registry.copy(),
                ),
                asyncio.to_thread(_discover_workflow_registry_sync),
            )
            # Shutdown can win while the worker threads are unwinding. Never
            # publish a discovery result into a closed session's registries.
            if startup.closed:
                return None
            _apply_extension_discovery(self._ctx, discovery, workflow_registry)
            self._ctx.mode_manager.refresh_workflow_bindings(
                self._ctx.workflow_registry.mode_default_map(),
                self._ctx.workflow_registry.mode_available_map(),
            )
            return None

        self._deferred_startup_task = startup.start_background(
            "extensions",
            load,
            degrade_on_error=True,
        )

    def _start_agent_runtime(self) -> None:
        """Load the conversation memory and provider after the first frame (AGX-02)."""
        self._runtime_pending = True
        startup = self._ctx.startup
        self._runtime_task = (
            startup.start_background(
                "agent_runtime", self._load_agent_runtime, degrade_on_error=True
            )
            if startup is not None
            else asyncio.create_task(self._load_agent_runtime(), name="agent-runtime")
        )

    def _runtime_loading(self) -> bool:
        """Whether input that needs the agent runtime must still wait for it."""
        return bool(vars(self).get("_runtime_pending", False))

    async def _load_agent_runtime(self) -> object:
        """Load the runtime, then release input queued while it loaded.

        Queued input drains even when loading failed, so each queued turn
        reports the failed dependency instead of waiting forever.
        """
        self._warm_mention_picker()
        failure: Exception | None = None
        try:
            await self._prepare_agent_runtime()
        except Exception as exc:  # noqa: BLE001 - recorded by the startup phase
            failure = exc
        finally:
            self._runtime_pending = False
        if self._msg_queue:
            self.advance()
        if failure is not None:
            raise failure
        self._tasks.start(self._prewarm_agents_hub(), name="agents-hub-prewarm")
        return None

    def _warm_mention_picker(self) -> None:
        """Ask git what changed now, off the loop, so the first ``@`` already shows it."""
        from agenthicc.tui.triggers.at_mention import AtMentionTrigger

        handler = self._ctx.trigger_registry.get("@")
        if isinstance(handler, AtMentionTrigger):
            handler.warm(Path.cwd())

    async def _prewarm_agents_hub(self) -> None:
        """Import the agents hub on a worker thread once the session is idle.

        ``/agents``, Ctrl+G and ← open the hub at once (AGX-05 §6) instead of
        paying for its first import on that keypress.
        """
        import importlib

        await asyncio.to_thread(
            importlib.import_module, "agenthicc.tui.workspace.agents_hub.overlay"
        )

    async def _prepare_agent_runtime(self) -> None:
        """Fold the conversation journal and build the provider off the event loop.

        Startup recovery that reads the conversation — paused workflows,
        provider-history readiness and an interrupted turn — runs once the
        memory exists.
        """
        ctx = self._ctx
        startup = ctx.startup
        conversation = ctx.session_conversation
        try:
            if startup is None:
                await conversation.load()
            else:
                await startup.run("provider_journal_restore", conversation.load, deferred=True)
        except Exception as exc:
            ctx.app_state.conversation.notify_transient(
                f"⚠ Conversation history could not be loaded ({type(exc).__name__}); "
                "agent requests are unavailable. See /startup."
            )
            raise
        self._restore_paused_workflow()
        self._install_subagent_notices()
        if self._ctx.resumed and (pending := self._pending_subagent_notices()):
            self._ensure_subagent_reconciliation()
            self._ctx.app_state.conversation.notify_transient(
                f"◆ {len(pending)} background pool(s) ended while you were away — Ctrl+O"
            )
        self._publish_session_readiness()
        self._notify_tool_history_recovery()
        # A previous session's in-progress workflow is announced, never
        # started automatically: the user decides what to do next.
        self._notify_incomplete_workflow()
        runner = ctx.agent_runner
        if isinstance(runner, _LazyAgentRunner):
            try:
                await runner.warm_up()
            except Exception as exc:  # noqa: BLE001 - the failed phase blocks turns
                ctx.llm_config_error = str(exc)
                ctx.app_state.conversation.notify_transient(f"⚠ LLM config error: {exc}")
        # TUX-02: the status line's context meter divides by this window. The
        # lookup reads lauren-ai's model registry, which the first frame may
        # not import, so the meter appears once the runtime has loaded.
        ctx.app_state.conversation.context_window.set(ctx.cfg.execution.effective_context_window())
        # PRD-129 Phase 3: auto-resume a direct turn the prior session left
        # interrupted (no-op on a clean start or when a workflow was in progress).
        if not await self._restore_pending_workflow_return():
            self._maybe_resume_interrupted_turn()

    async def _await_agent_runtime(self) -> None:
        """Join the post-frame conversation and provider phases before a turn.

        Raises :class:`StartupDependencyError` when either failed.
        """
        startup = self._ctx.startup
        if startup is None:
            return
        from agenthicc.runners.startup import ReadinessState

        for phase in ("provider_journal_restore", "provider"):
            state = startup.report(phase).state
            if state is ReadinessState.NOT_STARTED:
                continue
            if state is ReadinessState.LOADING:
                self._ctx.app_state.conversation.notify_transient("⏳ Loading agent runtime…")
            await startup.wait_for(phase)

    def _start_account_check(self) -> None:
        """Decide whether to show sponsored messages without blocking input."""
        self._account_task = asyncio.create_task(self._check_account(), name="account-check")

    async def _check_account(self) -> None:
        """Start sponsored messages for a free-tier account (best effort).

        The tier comes from a cache that stays fresh for a day, so an ordinary
        start does not touch the OS keyring; a stale cache is refreshed on a
        worker thread (AGX-02).
        """
        from agenthicc.auth import AuthClient

        auth = AuthClient()
        try:
            tier = await asyncio.to_thread(auth.account_tier)
        except Exception:  # noqa: BLE001 - sponsored messages never affect the session
            log.debug("account tier unavailable", exc_info=True)
            return
        if tier != "free":
            return
        from agenthicc.ads import AdRotator

        self._ad_task = asyncio.create_task(
            AdRotator(auth_client=auth, processor=self._ctx.processor).run(),
            name="sponsored-messages",
        )

    # ── agents hub (AGX-05) ───────────────────────────────────────────────────

    def open_agents_hub(self, tab: str = "", run_id: str = "") -> None:
        """Show the agents hub over the conversation (``/agents``, Ctrl+G, ←)."""
        from agenthicc.agents.definitions import AgentSpec
        from agenthicc.tui.conversation_store import AppState
        from agenthicc.tui.workspace.agents_hub import AgentsHub, DispatchDefaults, Tab
        from agenthicc.tui.workspace.agents_hub.overlay import AgentsHubOverlay
        from agenthicc.tui.workspace.agents_hub.sources import HubSources

        ctx = self._ctx
        overlays = self._workspace.overlays
        current = overlays.widget
        if isinstance(current, AgentsHubOverlay):
            conversation = ctx.app_state.conversation
            if tab:
                hub_tab = Tab(tab)
                current.hub.switch_tab(hub_tab)
                if hub_tab is Tab.NEEDS_YOU:
                    current.hub.select_attention_target(
                        conversation.agents_target(),
                        conversation.agents_item_target(),
                    )
            elif conversation.agents_toast_target() is not None:
                hub_tab = (
                    Tab.NEEDS_YOU
                    if conversation.background_toast_kind() == "needs"
                    else Tab.RUNNING
                )
                current.hub.switch_tab(hub_tab)
                item_id = (
                    conversation.agents_item_target()
                    if conversation.agents_toast_target() == conversation.agents_target()
                    else None
                )
                current.hub.select_attention_target(conversation.agents_toast_target(), item_id)
            elif conversation.background_needs_you():
                current.hub.switch_tab(Tab.NEEDS_YOU)
                current.hub.select_attention_target(
                    conversation.agents_target(),
                    conversation.agents_item_target(),
                )
            return
        service, settings = self._agents_hub_service()
        if service is None or settings is None:
            ctx.app_state.conversation.notify_transient(
                "Background agents are disabled by configuration"
            )
            return

        async def generate_definition(name: str, description: str) -> str:
            from agenthicc.agents.generation import generate_definition_draft

            return await generate_definition_draft(
                ctx.agent_runner,
                model_id=ctx.cfg.execution.effective_model(),
                name=name,
                description=description,
            )

        def effective_tools(spec: AgentSpec, policy_state: AppState) -> tuple[str, ...]:
            from agenthicc.plugins.registry import build_registry
            from agenthicc.runners.agent_turn import _effective_agent_tool_names
            from agenthicc.runners.session_tools import session_tools

            mcp_tools = ctx.mcp_registry.all_tools() if ctx.mcp_registry is not None else []
            project_tools: list[ToolLike] = [
                *ctx.reload.tools.current().tools,
                *session_tools(ctx),
                *mcp_tools,
            ]
            registry = build_registry(
                agent_name=spec.name,
                extra_tools=project_tools,
            )
            return _effective_agent_tool_names(spec, registry, policy_state)

        external_editor: Callable[[Path, Literal["project", "user"]], Awaitable[None]] | None = None
        from agenthicc.agents.external_editor import editor_is_configured, open_definition_in_editor

        if editor_is_configured():

            async def edit_definition(path: Path, scope: Literal["project", "user"]) -> None:
                async def run_editor() -> None:
                    self._workspace.suspend_for_external_process()
                    try:
                        hosted = self._hosted_view
                        if hosted is not None:
                            code = await hosted.edit_file(path, scope=scope)
                            if code:
                                raise RuntimeError(f"the editor exited with status {code}")
                        else:
                            await asyncio.to_thread(
                                open_definition_in_editor,
                                path,
                                scope=scope,
                                project_root=Path.cwd(),
                            )
                    finally:
                        self._workspace.resume_after_external_process()

                await self._input_session.run_terminal_handoff(run_editor)

            external_editor = edit_definition

        conversation = ctx.app_state.conversation
        if tab:
            hub_tab = Tab(tab)
            selected_session = conversation.agents_target() if hub_tab is Tab.NEEDS_YOU else None
        elif conversation.agents_toast_target() is not None:
            hub_tab = (
                Tab.NEEDS_YOU if conversation.background_toast_kind() == "needs" else Tab.RUNNING
            )
            selected_session = conversation.agents_toast_target()
        elif conversation.background_needs_you():
            hub_tab = Tab.NEEDS_YOU
            selected_session = conversation.agents_target()
        else:
            hub_tab = Tab.RUNNING
            selected_session = conversation.agents_target()

        hub = AgentsHub(
            ctx.console,
            store=service.store,
            supervisor=service.supervisor,
            settings=settings.manager,
            service=service,
            sources=HubSources.default(Path.cwd()),
            app_state=ctx.app_state,
            tab=hub_tab,
            select=selected_session,
            run_id=run_id,
            in_session=True,
            dispatch=DispatchDefaults(
                config_path=ctx.config_path,
                set_overrides=ctx.cfg_overrides,
                set_secret_overrides=ctx.cfg_secret_overrides,
                dangerously_skip_permissions=ctx.app_state.cli_flags.dangerously_skip_permissions,
            ),
            generate_definition=generate_definition,
            effective_tools=effective_tools,
            external_editor=external_editor,
        )
        item_target = (
            conversation.agents_item_target()
            if hub_tab is Tab.NEEDS_YOU and selected_session == conversation.agents_target()
            else None
        )
        hub.select_attention_target(selected_session, item_target)
        overlays.show(
            AgentsHubOverlay(
                hub,
                on_close=overlays.hide,
                on_result=self._switch_to,
                request_redraw=self._workspace._redraw,
            )
        )

    def _agents_hub_service(self) -> tuple[AgentsService | None, BackgroundSettings | None]:
        """The session's agents service, created when the hub first opens."""
        if self._agents_service is not None or self._agents_settings is not None:
            return self._agents_service, self._agents_settings
        from agenthicc.background import (
            AgentsService,
            BackgroundStore,
            BackgroundSupervisor,
            background_enabled,
            load_background_settings,
        )

        ctx = self._ctx
        settings = load_background_settings(
            config_path=ctx.config_path, overrides=ctx.cfg_overrides
        )
        self._agents_settings = settings
        if not background_enabled(settings):
            return None, settings
        store = BackgroundStore(settings.store_root)
        self._agents_service = AgentsService(
            store,
            BackgroundSupervisor.from_settings(store, settings),
            max_workers=settings.manager.max_in_flight_operations,
            poll_interval_s=settings.manager.maintenance_interval_s,
        )
        return self._agents_service, settings

    def _start_terminal_feedback(self) -> None:
        """The window title, the taskbar progress and notifications for an away user (TUX-10).

        Imported here, after the first frame, so the start-up module budget
        does not count them.
        """
        from agenthicc.tui.notifications import NotificationSink, TerminalPresence, TurnNotifier
        from agenthicc.tui.terminal.backend import get_backend

        backend = get_backend()
        app_state = self._ctx.app_state
        self._notification_sink = NotificationSink(backend, app_state)
        self._turn_notifier = TurnNotifier(app_state, self._notification_sink)
        self._turn_notifier.start()
        self._presence = TerminalPresence(app_state, backend)
        self._presence.start()

    def _stop_terminal_feedback(self) -> None:
        """Clear the progress and put the user's window title back."""
        notifier, self._turn_notifier = self._turn_notifier, None
        if notifier is not None:
            notifier.stop()
        presence, self._presence = self._presence, None
        if presence is not None:
            presence.stop()

    def _start_attention_routing(self) -> None:
        """Publish TUI presence and start the event-driven attention projection."""
        from agenthicc.background.attention import TUIAttentionLease
        from agenthicc.background.store import default_background_root
        from agenthicc.tui.attention import AgentAttentionRouter

        service, settings = self._agents_hub_service()
        if settings is None:
            return
        root = settings.store_root or default_background_root()
        lease = TUIAttentionLease(root)
        try:
            lease.acquire()
        except OSError:
            log.exception("could not acquire the TUI attention lease")
        else:
            self._attention_lease = lease

        if service is None:
            return

        sink = self._notification_sink
        router = AgentAttentionRouter(
            service,
            settings,
            self._ctx.app_state,
            send_terminal_notification=sink.background if sink is not None else None,
        )
        self._attention_task = self._tasks.start(router.run(), name="background-attention-router")

    def _switch_to(self, result: HubResult) -> None:
        """Leave this session for another; this one reopens when that one ends."""
        overlays = self._workspace.overlays
        if result.action == "subagent" and result.session_id:
            # A worker of this session's turn: its transcript, over the conversation.
            pool_id, _, worker_id = result.session_id.partition(":")
            overlays.hide()
            target = self._transcript_target(pool_id, worker_id)
            if target is not None:
                self._open_subagent_transcript(target)
            return
        if result.session_id is None or result.action not in ("attach", "open_saved"):
            overlays.hide()
            return
        blocker = self._switch_blocker()
        if blocker is not None:
            self._ctx.app_state.conversation.notify_transient(blocker)
            return
        self._switch = SessionSwitch(
            "attach" if result.action == "attach" else "open_saved",
            result.session_id,
            origin=self._ctx.session_id,
            origin_cwd=os.getcwd(),
        )
        overlays.hide()
        self._input_session.request_exit()

    def _switch_blocker(self) -> str | None:
        """Why this session cannot be closed for a switch right now, or ``None``.

        Closing the session cancels everything it owns, so a switch is allowed only when the
        session is settled. ``_agent_task`` alone does not say so: it is empty between a
        workflow's phases, while a parent that has yielded waits on its subagents, and while
        a message is queued or an approval is open. Closing then still cancelled the workflow
        (it came back paused with the agent Idle) and every worker. A paused workflow runs
        nothing, so it does not block. :meth:`HostedBackground._settled` asks the same
        question before it closes a detached runtime.
        """
        task = self._agent_task
        if task is not None and not task.done():
            return "Finish or stop the current turn before switching to another agent"
        handle = self._workflow_handle
        if handle is not None and handle.lifecycle in {"running", "pausing", "resuming"}:
            return "Pause or stop the running workflow before switching to another agent"
        if len(self._msg_queue) > 0:
            return "Wait for the queued messages to be sent before switching to another agent"
        if self._ctx.app_state.pending_approval() is not None:
            return "Answer the open approval before switching to another agent"
        source = self._subagent_notices
        if source is not None and (
            source.has_pending() or any(not item.task.done() for item in source.registry.handles())
        ):
            return "Wait for the subagents to finish before switching to another agent"
        return None

    @property
    def switch(self) -> SessionSwitch | None:
        """Where to go when this session ends: another agent, or the hub."""
        if self._switch is not None:
            return self._switch
        if self._background_handoff_state == "started":
            return SessionSwitch(
                "hub", self._ctx.session_id, origin=self._ctx.session_id, origin_cwd=os.getcwd()
            )
        return None

    async def _open_agents_hub_command(self, command: OpenAgentsHubCommand) -> None:
        self.open_agents_hub(command.tab, command.run_id)

    # ── welcome and first run (TUX-03) ───────────────────────────────────────

    async def _show_welcome(self) -> None:
        """Print the header and any pre-flight notice, then ask about a new directory.

        The facts are gathered on a worker thread (the state file, the git
        branch, the pre-flight check, the suggestion); the loop only prints.
        Nothing is fetched: the check reads configuration and the environment.
        A failure degrades the ``preflight`` start-up phase, never the session.
        """
        startup = self._ctx.startup
        if startup is None:
            await self._welcome()
        else:
            await startup.run("preflight", self._welcome, degrade_on_error=True)

    async def _welcome(self) -> None:
        from agenthicc.runners.first_run import prepare_first_run

        ctx = self._ctx
        app_state = ctx.app_state
        cwd = Path(os.getcwd())
        report = await asyncio.to_thread(
            prepare_first_run,
            config=ctx.cfg,
            env=os.environ,
            cwd=cwd,
            mode=app_state.active_mode().name,
            session_id=ctx.session_id,
            keymap=app_state.keymap(),
        )
        self._tip_index = report.tip_index
        self._print_welcome(report)
        app_state.conversation.suggestion.set(report.suggestion)
        # A turn may write AGENTS.md; the suggestion follows when it ends.
        app_state.conversation.agent_state.subscribe(self._refresh_suggestion)
        if report.plan_mode and app_state.active_mode().name == "Safe":
            ctx.mode_manager.set_by_name("Plan")
        if report.ask_workspace:
            self._ask_workspace(cwd)

    def _print_welcome(self, report: FirstRun) -> None:
        """The header (unless ``[ui] banner = "off"``), then one notice per failed check."""
        from agenthicc.tui.workspace.formatters import short_model
        from agenthicc.tui.workspace.notice import Notice

        ctx = self._ctx
        console = ctx.console
        ui = ctx.cfg.ui
        provider = ctx.cfg.execution.provider
        if ui.banner != "off":
            from agenthicc.effort import effort_indicator
            from agenthicc.tui.welcome import WelcomeInfo, print_welcome

            print_welcome(
                console,
                WelcomeInfo(
                    version=report.version,
                    model=short_model(ctx.model_label, default_provider=provider),
                    effort=effort_indicator(ctx.effort.resolution().value),
                    provider=provider,
                    mode=ctx.app_state.active_mode().name,
                    directory=Path(os.getcwd()),
                    home=Path.home(),
                    branch=report.branch,
                    whats_new=report.whats_new,
                    # A screen reader would read the mascot's characters out.
                    mascot=(report.first_run or ui.banner == "full") and not ui.screen_reader,
                ),
            )
        for issue in report.issues:
            console.print(
                Notice(issue.severity, issue.text, words=ui.screen_reader), highlight=False
            )
        blocking = next((issue for issue in report.issues if issue.blocking), None)
        self._credential_issue = blocking
        if blocking is None and ctx.llm_config_error:
            console.print(
                Notice(
                    "error", f"LLM config error: {ctx.llm_config_error}", words=ui.screen_reader
                ),
                highlight=False,
            )

    def _ask_workspace(self, directory: Path) -> None:
        """Ask "Work in <directory>?" once, in a dialog over the composer (TUX-03 §2.4)."""
        from agenthicc.project_instructions import project_instruction_files
        from agenthicc.tui.workspace.overlays.workspace_trust import WorkspaceTrustOverlay

        overlays = self._workspace.overlays
        overlays.show(
            WorkspaceTrustOverlay(
                directory,
                instruction_files=project_instruction_files(directory),
                on_decision=lambda decision: self._remember_workspace(directory, decision),
                on_choose_directory=self._switch_directory,
                on_dismiss=overlays.hide,
                settings=self._dialog_settings(self._answer_context()),
            )
        )

    def _remember_workspace(self, directory: Path, decision: str) -> None:
        from agenthicc.plugins.trust import current_extension_trust

        current_extension_trust().remember_workspace(directory, decision)
        if decision == "plan":
            self._ctx.mode_manager.set_by_name("Plan")
        self._workspace.overlays.hide()

    def _switch_directory(self, directory: Path) -> None:
        """Leave this session for a new one in *directory*."""
        self._switch = SessionSwitch(
            "directory", str(directory), origin=self._ctx.session_id, origin_cwd=os.getcwd()
        )
        self._workspace.overlays.hide()
        self._input_session.request_exit()

    def _refresh_suggestion(self) -> None:
        """Replace a stale ``/init`` suggestion once ``AGENTS.md`` exists."""
        from agenthicc.tui.suggestions import agents_md_missing, tip_for

        conversation = self._ctx.app_state.conversation
        current = conversation.suggestion()
        if current is not None and current.kind == "init" and not agents_md_missing(Path.cwd()):
            conversation.suggestion.set(tip_for(self._tip_index, self._ctx.app_state.keymap()))

    def _blocked_by_credentials(self, text: str) -> bool:
        """Refuse a prompt the provider cannot accept; say why and open ``/model``.

        Only a failed credential check blocks (TUX-03 §2.3), and it is checked
        again here, so a ``/model`` switch or a key exported since start-up
        unblocks it. Slash commands never reach the provider and are not held.
        """
        issue = self._credential_issue
        if issue is None or text.startswith("/"):
            return False
        from agenthicc.runners.preflight import check_credentials
        from agenthicc.tui.workspace.notice import Notice

        current = check_credentials(self._ctx.cfg, os.environ)
        self._credential_issue = current
        if current is None:
            return False
        ui = self._ctx.cfg.ui
        self._ctx.console.print(
            Notice(current.severity, current.text, words=ui.screen_reader), highlight=False
        )
        self._set_input_text(text)  # keep what was typed, ready to send again
        self.dispatch_slash("/model")
        return True

    # ── the primary agent (AGX-09) ───────────────────────────────────────────

    async def _cycle_agent_command(self, _command: CycleAgentCommand) -> None:
        self.cycle_agent()

    def cycle_agent(self) -> None:
        """Tab: talk to the next primary agent from the next turn."""
        names = [spec.name for spec in self._ctx.agents_registry.primary()]
        if not names:
            return
        current = self._ctx.app_state.agent()
        following = names[(names.index(current) + 1) % len(names)] if current in names else names[0]
        self.select_agent(following)

    def select_agent(self, name: str) -> str:
        """Choose the primary agent; returns what happened, for ``/agent NAME``."""
        spec = self._ctx.agents_registry.get(name)
        if spec is None or not spec.primary:
            available = ", ".join(sorted(item.name for item in self._ctx.agents_registry.primary()))
            return f"{name!r} is not a primary agent. Choose one of: {available}."
        self._ctx.app_state.agent.set(spec.name)
        message = f"Agent: {spec.name} — from the next turn"
        self._ctx.app_state.conversation.notify_transient(message)
        return message

    def open_agent_picker(self) -> None:
        """``/agent``: choose among the primary agents (AGX-09's library list)."""
        from agenthicc.agents.selection import DEFAULT_AGENT, project_default
        from agenthicc.tui.workspace.overlays.choice_picker import ChoicePickerOverlay
        from agenthicc.tui.workspace.picker import PickerRow

        overlays = self._workspace.overlays
        current = self._ctx.app_state.agent()
        default = project_default(Path.cwd()) or DEFAULT_AGENT
        rows = [
            PickerRow(
                value=spec.name,
                label=spec.name,
                detail=spec.description
                + (" (project default)" if spec.name == default else "")
                + (" (current)" if spec.name == current else ""),
            )
            for spec in self._ctx.agents_registry.primary()
        ]
        overlay: ChoicePickerOverlay[str] = ChoicePickerOverlay(
            "Agent",
            rows,
            subtitle="the next turn talks to the one you choose",
            choose=self.select_agent,
            close=overlays.hide,
        )
        overlay.picker.empty = "No primary agents are defined."
        overlay.select_value(current)
        overlays.show(overlay)

    # ── command palette (TUX-05 §2.4) ────────────────────────────────────────

    async def _open_shortcuts_command(self, _command: OpenShortcutsCommand) -> None:
        """``?`` on an empty prompt: the same page as ``/shortcuts`` (TUX-10 §2.6)."""
        self.dispatch_slash("/shortcuts")

    async def _open_palette_command(self, _command: OpenPaletteCommand) -> None:
        self.open_palette()

    def open_palette(self) -> None:
        """Ctrl+P on an empty prompt: every command, key action and theme."""
        from agenthicc.tui.actions import PALETTE_ACTIONS
        from agenthicc.tui.theme import available_themes
        from agenthicc.tui.triggers.slash_command import SlashCommandTrigger as _Slash
        from agenthicc.tui.workspace.overlays.palette import CommandPaletteOverlay

        handler = self._ctx.trigger_registry.get("/")
        commands = (
            handler
            if isinstance(handler, _Slash)
            else _Slash(self._ctx.cmd_registry, self._ctx.workflow_registry)
        )
        overlays = self._workspace.overlays
        task = self._agent_task
        overlays.show(
            CommandPaletteOverlay(
                commands=commands,
                cwd=Path.cwd(),
                keymap=self._ctx.app_state.keymap(),
                actions=PALETTE_ACTIONS,
                themes=available_themes(Path.cwd()),
                run=self._run_palette_item,
                close=overlays.hide,
                busy=task is not None and not task.done(),
            )
        )

    def _run_palette_item(self, item: PaletteItem) -> None:
        """Run what the palette chose, the way its key or command would."""
        from agenthicc.tui.runtime import (
            BackgroundWorkCommand,
            CycleAgentCommand,
            SendMessageCommand,
        )

        bus = self._ctx.command_bus
        if item.kind == "insert":
            self._set_input_text(item.text)
            return
        if item.kind in ("command", "theme"):
            text = item.text if item.kind == "command" else f"/theme {item.text}"
            self._tasks.start(
                bus.dispatch_async(SendMessageCommand(text=text)), name="palette-command"
            )
            return
        match item.text:
            case "agents.open_hub":
                self.open_agents_hub("")
            case "subagents.focus":
                self.open_subagents()
            case "composer.mode_cycle":
                mode = self._ctx.mode_manager.cycle()
                self._ctx.app_state.conversation.notify_transient(f"Switched to {mode.name} mode")
            case "agents.cycle":
                self._tasks.start(bus.dispatch_async(CycleAgentCommand()), name="palette-agent")
            case "work.background":
                self._tasks.start(
                    bus.dispatch_async(BackgroundWorkCommand()), name="palette-background"
                )

    # ── model switching (TUX-05 §2.5) ────────────────────────────────────────

    def switch_model(self, choice: ModelChoice) -> str:
        """Use *choice* from the next turn; while a turn runs, after it ends."""
        if not choice.available:
            return f"{choice.credential.source} is not set"
        task = self._agent_task
        if task is not None and not task.done():
            self._pending_model = choice
            # The caller says it: /model through ctx.notify, a picker in its status row.
            return f"model {choice.label} after this turn"
        return self._apply_model(choice)

    def _apply_model(self, choice: ModelChoice) -> str:
        """Fork the runner for *choice* through the start-up factory and say so."""
        from agenthicc.runners.model_switch import execution_for, short_model
        from agenthicc.tui.workspace.notices import MODEL_CHANGED

        ctx = self._ctx
        if choice.provider == "chatgpt":
            from agenthicc.providers.chatgpt.policy import unsupported_effort

            effort_refusal = unsupported_effort(ctx.cfg.execution.effort)
            if effort_refusal:
                return f"Cannot use {choice.label}: {effort_refusal}"
        try:
            execution = execution_for(ctx.cfg, choice)
        except ValueError as exc:
            return f"Cannot use {choice.label}: {exc}"
        previous = ctx.model_label
        runner = ctx.agent_runner
        if isinstance(runner, _LazyAgentRunner):
            forked = runner.for_execution(execution, conversation_id=ctx.session_id)
        else:
            from functools import partial

            from agenthicc.config import build_llm_config

            forked = _LazyAgentRunner(
                partial(build_llm_config, execution, conversation_id=ctx.session_id),
                cassette_dir=None,
            )
        ctx.agent_runner = cast("AgentRunnerBase", forked)
        # Workflow runs are built from this session-owned base, not from ctx.
        self._wf_config_base = replace(self._wf_config_base, agent_runner=ctx.agent_runner)
        ctx.cfg.execution = execution
        ctx.llm_config_error = None
        label = f"{execution.provider}/{execution.effective_model()}"
        ctx.model_label = label
        ctx.app_state.conversation.model_name.set(label)
        ctx.app_state.conversation.plan_usage.set(execution.provider == "chatgpt")
        ctx.app_state.conversation.append_event(
            MODEL_CHANGED,
            {
                "provider": execution.provider,
                "model": execution.effective_model(),
                "profile": choice.profile,
                "previous": previous,
            },
        )
        return f"model {short_model(execution.effective_model())} from the next turn"

    def save_model(self, choice: ModelChoice) -> str:
        """Save *choice* as ``[execution]`` provider/model (or profile) in the user config."""
        from agenthicc.tui.preferences import save_config_value

        try:
            save_config_value("execution", "profile", choice.profile)
            save_config_value("execution", "provider", choice.provider)
            path = save_config_value("execution", "model", choice.model)
        except (OSError, ValueError) as exc:
            return f"Could not save the model: {exc}"
        return f"Saved {choice.profile or choice.label} as the default in {path}"

    def _live_effort(self) -> str:
        """The session's effective effort, read before every provider request of a turn.

        This is what lets ``/effort`` change a running turn: the turn's transport
        asks here for each request instead of keeping the value it started with.
        """
        return self._ctx.effort.resolution().value

    def set_effort(self, value: str) -> None:
        """Use *value* (already validated) as this session's effort, at once.

        ``--effort`` still wins while it is set: the value is recorded, and the
        effective effort is re-resolved into ``cfg.execution`` (read by the next turn
        and by compaction) and the status line. ``/effort LEVEL`` runs immediately
        while a turn runs; that turn reads :meth:`_live_effort` before each provider
        request, so it applies from its next request, not to one already in flight.
        """
        ctx = self._ctx
        ctx.effort.session = value
        resolved = ctx.effort.resolution().value
        ctx.cfg.execution = replace(ctx.cfg.execution, effort=resolved)
        ctx.app_state.conversation.effort.set(resolved)

    def _apply_pending_model(self) -> None:
        """A model chosen during the turn applies once the turn has ended."""
        choice = self._pending_model
        if choice is None:
            return
        self._pending_model = None
        self._apply_model(choice)

    # ── transcript view, fullscreen and /rewind (TUX-09) ─────────────────────

    def _transcript_controller(self) -> TranscriptController:
        """The one controller that opens the transcript view (built on first use)."""
        if self._transcript is not None:
            return self._transcript
        from agenthicc.tui.diagnostics import diagnostics_log_path
        from agenthicc.tui.terminal.backend import get_backend
        from agenthicc.tui.transcript.controller import TranscriptController

        ctx = self._ctx
        workspace = self._workspace
        hosted = self._hosted_view
        controller = TranscriptController(
            session_id=ctx.session_id,
            console=ctx.console,
            state=ctx.app_state,
            handoff=self._input_session.run_terminal_handoff,
            spawn=lambda coroutine, name: self._tasks.start(coroutine, name=name),
            suspend=workspace.suspend_for_external_process,
            resume=workspace.resume_after_external_process,
            hold=workspace.scroll.hold,
            release=workspace.scroll.release,
            notify=ctx.app_state.conversation.notify,
            rewind=self._rewind_to,
            busy=lambda: self._agent_task is not None and not self._agent_task.done(),
            backend=(lambda: hosted.terminal) if hosted is not None else get_backend,
            log_path=lambda: diagnostics_log_path(ctx.session_id),
        )
        self._transcript = controller
        return controller

    def open_transcript(self, kind: Literal["history", "logs", "rewind"]) -> None:
        """``/history``, ``/logs`` and ``/rewind``: the transcript view."""
        view_kind: ViewKind = kind
        self._transcript_controller().open(view_kind)

    def open_details(self, title: str, renderables: Sequence[RenderableType]) -> None:
        """A dialog's ``Ctrl+T``: its full arguments or diff, in the transcript view."""
        self._transcript_controller().open_document(title, renderables)

    async def _open_transcript_command(self, _command: OpenTranscriptCommand) -> None:
        """Ctrl+T: the view, with the last tool call selected and expanded."""
        self._transcript_controller().open("tool")

    async def _scroll_pane_command(self, command: ScrollPaneCommand) -> None:
        self._workspace.scroll_pane(command.action)

    def toggle_fullscreen(self) -> bool:
        """``/fullscreen``: switch the layout for this session; return whether it is on."""
        ui = self._ctx.cfg.ui
        if self._workspace.fullscreen:
            self._workspace.leave_fullscreen()
        elif ui.screen_reader:
            self._ctx.app_state.conversation.notify(
                "warning", "A screen reader follows the scrollback better: staying inline."
            )
        else:
            self._workspace.enter_fullscreen()
        self._input_session.sync_reporting()
        return self._workspace.fullscreen

    def _rewind_to(self, prompt: str, turn: int) -> None:
        """Fork the conversation before user turn *turn* and continue in the fork."""
        self._tasks.start(self._fork_and_switch(turn), name="rewind")

    async def _fork_and_switch(self, turn: int) -> None:
        from agenthicc.tui.transcript.fork import fork_session

        conversation = self._ctx.app_state.conversation
        try:
            fork = await asyncio.to_thread(fork_session, self._ctx.session_id, turn)
        except (OSError, ValueError) as exc:
            conversation.notify("error", f"Could not rewind: {exc}")
            return
        if not fork.memory:
            conversation.notify_transient(
                "The model does not remember the earlier turns of this fork", duration=6.0
            )
        self._switch = SessionSwitch(
            "fork", fork.session_id, origin=self._ctx.session_id, origin_cwd=os.getcwd()
        )
        self._input_session.request_exit()

    # ── subagents (AGX-08) ───────────────────────────────────────────────────

    async def _open_subagents_command(self, _command: OpenSubagentsCommand) -> None:
        self.open_subagents()

    def _foreground_pool(self) -> SubagentPool | None:
        """The visible subagent pool a running tool call still waits on, if any."""
        from agenthicc.subagents.pool import active_pool

        conversation = self._ctx.app_state.conversation
        foreground = conversation.subagent_foreground()
        state = conversation.subagent_pool_state()
        pool_id = (
            state.pool_id
            if state is not None and state.pool_id in foreground
            else min(foreground, default="")
        )
        return active_pool(pool_id) if pool_id else None

    async def _background_work_command(
        self,
        _command: BackgroundWorkCommand,
    ) -> None:
        """Ctrl+B: move every command and the subagent pool a turn waits on to the background."""
        conversation = self._ctx.app_state.conversation
        moved: list[str] = []
        refused: list[str] = []

        manager = self._ctx.terminal_manager
        waiting = len(manager.foreground_commands()) if manager is not None else 0
        if manager is not None and waiting:
            blocker = manager.background_blocker()
            requested = 0 if blocker is not None else manager.request_background_foreground()
            if requested:
                moved.append(f"{requested} command{'s' if requested != 1 else ''}")
            elif blocker is not None:
                refused.append(f"cannot background the command: {blocker}")
            else:
                refused.append("the command is already moving to the background")

        pool = self._foreground_pool()
        if pool is not None and pool.request_background():
            moved.append(f"{pool.state.total} subagent worker(s)")

        if moved:
            notice = f"◈ Backgrounding {' and '.join(moved)}"
            conversation.notify_transient("; ".join([notice, *refused]))
        elif refused:
            conversation.notify_transient(refused[0].capitalize())
        else:
            conversation.notify_transient("Nothing in the foreground to background")

    def _hint_finished_terminals(self, terminal_manager: TerminalManager) -> None:
        """Wake the session for each terminal that ended and has not been announced (COMM-02).

        The notice itself is read from the manager by the session's notice
        source at the next boundary; this only makes sure a session that is idle
        looks now. Without a running loop (start-up) the periodic reconcile does.
        """
        fresh = {
            record.terminal_id for record in terminal_manager.unannounced_finished()
        } - self._terminals_hinted
        if not fresh or self._install_subagent_notices() is None:
            return
        self._terminals_hinted |= fresh
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._hint_subagent_activity()

    def _project_foreground_commands(self, terminal_manager: TerminalManager) -> None:
        """Tell the reactive state which commands a running tool call waits on."""
        handles = frozenset(command.handle_id for command in terminal_manager.foreground_commands())
        conversation = self._ctx.app_state.conversation
        if handles != conversation.foreground_commands():
            conversation.foreground_commands.set(handles)

    def open_subagents(self) -> None:
        """Ctrl+O, ``/subagents``: the subagent panel with focus (AGX-08 §5.2)."""
        self._tasks.start(self._show_subagents(), name="subagents")

    def _subagents_root(self) -> Path:
        """Where this session's pools keep their worker transcripts."""
        from agenthicc.memory.journal import journal_path_for

        return journal_path_for(self._ctx.session_id).parent / "subagents"

    async def _show_subagents(self) -> None:
        from agenthicc.tui.workspace.overlays.subagents import SubagentsOverlay, load_earlier

        conversation = self._ctx.session_conversation
        earlier = await asyncio.to_thread(
            load_earlier,
            self._subagents_root(),
            journal=conversation.journal if conversation is not None else None,
        )
        # The ledger belongs to the event loop, so its figures are read here, not
        # in the loading thread.
        earlier = tuple(pool.with_usage(self._ctx.usage_ledger) for pool in earlier)
        overlays = self._workspace.overlays
        if overlays.active and not isinstance(overlays.widget, SubagentsOverlay):
            return  # an approval or another screen took the terminal meanwhile
        overlays.show(
            SubagentsOverlay(
                self._ctx.app_state,
                earlier=earlier,
                open_transcript=self._open_subagent_transcript,
                stop=self._stop_subagent,
                dismiss=self._dismiss_subagent,
                close=overlays.hide,
                retry=self._retry_subagent,
            )
        )

    def _open_subagent_transcript(
        self, target: TranscriptTarget, *, back: Callable[[], None] | None = None
    ) -> None:
        from agenthicc.tui.workspace.overlays.subagents import SubagentTranscriptOverlay

        overlays = self._workspace.overlays

        def close() -> None:
            overlays.hide()
            if back is not None:
                back()

        overlays.show(
            SubagentTranscriptOverlay(
                self._ctx.app_state, target, stop=self._stop_subagent, close=close
            )
        )

    def _stop_subagent(self, pool_id: str, worker_id: str) -> bool:
        """``x``: stop one worker; the others and the turn go on (AGX-08 §5.4)."""
        from agenthicc.subagents.pool import active_pool

        pool = active_pool(pool_id)
        if pool is None or not pool.stop_worker(worker_id):
            return False
        worker = pool.state.worker(worker_id)
        label = worker.label if worker is not None else worker_id
        self._ctx.app_state.conversation.notify_transient(f"Stopping {label}")
        return True

    def _retry_subagent(self, pool_id: str, worker_id: str) -> bool:
        """Retry one failed or cancelled worker without re-running its siblings."""
        from agenthicc.subagents.pool import retryable_pool

        pool = retryable_pool(pool_id)
        if pool is None:
            return False
        self._tasks.start(
            self._retry_subagent_async(pool, worker_id),
            name=f"subagent-retry-{worker_id}",
        )
        self._ctx.app_state.conversation.notify_transient("Retrying subagent worker")
        return True

    async def _retry_subagent_async(self, pool: SubagentPool, worker_id: str) -> None:
        from agenthicc.subagents.pool import SubagentAdmissionError

        try:
            result = await pool.retry_worker(worker_id)
        except SubagentAdmissionError as exc:
            self._ctx.app_state.conversation.notify_transient(f"Cannot retry: {exc}")
            return
        if result is None:
            self._ctx.app_state.conversation.notify_transient(
                "This subagent worker can no longer be retried"
            )

    def _dismiss_subagent(self, pool_id: str, worker_id: str) -> bool:
        """``x`` on a failed row: remove it from the panel."""
        from dataclasses import replace as dataclass_replace

        from agenthicc.subagents.pool import active_pool, retryable_pool

        pool = active_pool(pool_id) or retryable_pool(pool_id)
        if pool is not None:
            return pool.dismiss_worker(worker_id)
        conversation = self._ctx.app_state.conversation
        state = conversation.subagent_pool_state()
        worker = state.worker(worker_id) if state is not None and state.pool_id == pool_id else None
        if state is None or worker is None or worker.status != "failed":
            return False
        conversation.subagent_pool_state.set(
            state.with_worker(dataclass_replace(worker, dismissed=True))
        )
        return True

    def _transcript_target(self, pool_id: str, worker_id: str) -> TranscriptTarget | None:
        """The current pool's transcript of *worker_id*, with its siblings."""
        from agenthicc.tui.workspace.overlays.subagents import TranscriptTarget

        state = self._ctx.app_state.conversation.subagent_pool_state()
        if state is None or state.pool_id != pool_id or state.transcripts is None:
            return None
        ids = [worker.worker_id for worker in state.workers]
        index = ids.index(worker_id) if worker_id in ids else 0
        return TranscriptTarget(state.pool_id, state.workers, state.transcripts, index)

    def _open_requester_transcript(
        self, requester: ApprovalRequester, request: ApprovalRequest
    ) -> None:
        """``o`` in a worker's approval prompt: its transcript, then the prompt."""
        app_state = self._ctx.app_state
        target = self._transcript_target(requester.pool_id, requester.worker_id)
        if target is None:
            app_state.conversation.notify_transient(f"No transcript for {requester.label}")
            return

        def back() -> None:
            if app_state.pending_approval() is request:
                self._workspace.overlays.show(self._approval_overlay(request))

        self._open_subagent_transcript(target, back=back)

    # ── public routing ────────────────────────────────────────────────────────

    def dispatch_slash(self, text: str) -> bool:
        """Dispatch a registered command or skill trigger."""
        command_name = text.strip().split(None, 1)[0] if text.strip() else ""
        if command_name in _BACKGROUND_HANDOFF_COMMANDS:
            return self._request_background_handoff()

        from agenthicc.commands import CommandContext
        from agenthicc.plugins.registry import build_registry

        ctx = self._ctx
        project_tools: list[ToolLike] = list(ctx.reload.tools.current().tools)
        # Most slash commands are local/read-only and do not need browser
        # tool schemas. Iterating the session proxy here would import an
        # optional browser package merely to run /status or /startup. The
        # explicit /tools view is the user-facing browser-tool selection
        # boundary; agent/workflow turns iterate it at their own dependency
        # boundary below.
        schedule_manager = None
        schedule_repository_root = ""
        if command_name in {"/schedule", "/schedules"}:
            from agenthicc.schedules import ScheduleManager, ScheduleStore

            schedule_manager = ScheduleManager(ScheduleStore())
            schedule_repository_root = str(
                ctx.workspace_scope.primary_root if ctx.workspace_scope is not None else Path.cwd()
            )
        if command_name == "/tools":
            project_tools.extend(ctx.browser_tools)
        if ctx.mcp_registry is not None:
            project_tools.extend(ctx.mcp_registry.all_tools())
        tool_registry = build_registry(extra_tools=project_tools)
        context = CommandContext(
            text=text,
            args=" ".join(text.split()[1:]),
            model=ctx.model_label,
            console=ctx.console,
            config=ctx.cfg,
            session_id=ctx.session_id,
            skills=ctx.reload.skills.current().value,
            active_agent="default",
            command_registry=ctx.cmd_registry,
            tools=tool_registry.tools,
            tool_sources=tool_registry.sources,
            workflow_registry=ctx.workflow_registry,
            mcp_manager=ctx.mcp_manager,
            startup=ctx.startup,
            frame_stats=self._workspace.frame_stats,
            loop_lag=lambda: vars(self).get("_loop_lag"),
            wake_recoveries=lambda: self._subagent_wake_recoveries,
            keymap_service=vars(self).get("_keymap_service"),
            mode_manager=ctx.mode_manager,
            terminal_manager=ctx.terminal_manager,
            set_pending_skill=self._set_pending_skill,
            set_pending_menu=self._workspace.overlays.show,
            close_overlay=self._workspace.overlays.hide,
            set_pending_replay=self._set_pending_replay,
            reload=self._request_extension_reload,
            reload_report=ctx.reload.last_report,
            capability_catalog=lambda: self._describe_capability_catalog(tool_registry),
            authored=ctx.authored if command_name == "/authored" else None,
            start_task=lambda coro: self._tasks.start(coro, name="extension-command"),
            set_input_text=self._set_input_text,
            usage_snapshot=self._usage_snapshot,
            cancel_active=self._cancel_active_task,
            list_workflow_runs=self._list_workflow_runs,
            resume_workflow=self._resume_workflow_from_overlay,
            repair_session_history=self._repair_session_history,
            loop_manager=vars(self).get("_loop_manager"),
            schedule_manager=schedule_manager,
            schedule_repository_root=schedule_repository_root,
            schedule_config_path=ctx.config_path or "",
            open_agents_hub=self.open_agents_hub,
            toggle_dnd=self._toggle_dnd,
            open_subagents=self.open_subagents,
            select_agent=self.select_agent,
            open_agent_picker=self.open_agent_picker,
            switch_model=self.switch_model,
            save_model=self.save_model,
            effort=ctx.effort,
            set_effort=self.set_effort,
            app_state=ctx.app_state,
            transient_notify=ctx.app_state.conversation.notify,
            open_transcript=self.open_transcript,
            toggle_fullscreen=self.toggle_fullscreen,
            # A callable, so the catalog is built only if this command asks for it.
            model_catalog=lambda: ctx.model_catalog,
        )
        handled = bool(self._cmd_dispatcher.dispatch(text, context))
        self._refresh_suggestion()  # /init write may have created AGENTS.md
        return handled

    def _toggle_dnd(self) -> bool:
        conversation = self._ctx.app_state.conversation
        enabled = not conversation.background_dnd()
        conversation.background_dnd.set(enabled)
        if enabled:
            conversation.background_toast.set(None)
            conversation.background_toast_kind.set(None)
            conversation.agents_toast_target.set(None)
        return enabled

    def _embedded_terminal_hooks(self) -> TerminalHooks:
        """Ctrl+X Ctrl+E and Ctrl+L in an answer composer use this session's terminal."""
        from agenthicc.tui.input.unified_session import TerminalHooks

        main = self._input_session.terminal_hooks
        return TerminalHooks(
            suspend=main.suspend,
            resume=main.resume,
            repaint=main.repaint,
            runtime_dir=main.runtime_dir,
            handoff=self._input_session.run_terminal_handoff,
            edit_prompt=main.edit_prompt,
        )

    def _set_input_text(self, text: str) -> None:
        """Put a registry selection in the composer without submitting it."""
        self._input_session.set_text(text)

    def _usage_snapshot(self) -> UsageSnapshot:
        """Read one local usage snapshot without touching the active runner."""
        from agenthicc.commands.command import UsageSnapshot
        from agenthicc.runners.usage_ledger import UsageCategory

        conversation = self._ctx.app_state.conversation
        task = self._agent_task
        ledger = self._ctx.usage_ledger
        if ledger is not None:
            ledger_snapshot = ledger.snapshot()
            wake_usage = ledger.snapshot(category=UsageCategory.WAKE)
            agent_usage = ledger.snapshot(category=UsageCategory.AGENT)
            return UsageSnapshot(
                input_tokens=ledger_snapshot.input_tokens,
                output_tokens=ledger_snapshot.output_tokens,
                cost_usd=ledger_snapshot.cost_usd,
                active_run=bool(task is not None and not task.done()),
                queue_depth=len(self._msg_queue),
                usage_status=ledger_snapshot.usage_status,
                cost_status=ledger_snapshot.cost_status,
                calls=ledger_snapshot.calls,
                known_calls=ledger_snapshot.known_calls,
                unavailable_calls=ledger_snapshot.unavailable_calls,
                provisional_calls=ledger_snapshot.provisional_calls,
                durability_status=ledger_snapshot.durability_status,
                agent_tokens=agent_usage.total_tokens,
                wake_tokens=wake_usage.total_tokens,
                wake_calls=wake_usage.calls,
            )
        return UsageSnapshot(
            input_tokens=int(conversation.tokens_in()),
            output_tokens=int(conversation.tokens_out()),
            cost_usd=float(conversation.cost_usd()),
            active_run=bool(task is not None and not task.done()),
            queue_depth=len(self._msg_queue),
        )

    def _cancel_active_task(self) -> bool:
        """Request cancellation through the same owner used by Ctrl+C."""
        from agenthicc.tui.input.unified_session import InputMode

        task = self._agent_task
        if task is None or task.done():
            # A cancellation request can race the task's finalizer.  Do not
            # leave the input pipeline in STREAMING while the task reference
            # is already finished; otherwise Ctrl+C is treated as another
            # interrupt instead of the idle exit sequence.
            self._input_session.set_mode(InputMode.IDLE)
            return False
        # Esc/Ctrl+C first stops the owned terminal currently awaited by this
        # turn, then cancels the agent task.  The process group therefore does
        # not outlive a cancelled foreground wait.
        terminal_manager = self._ctx.terminal_manager
        if self._subagent_wake_active:
            self._ctx.app_state.conversation.subagent_wake_paused.set(True)
            self._subagent_wake_active = False
        try:
            if terminal_manager is not None:
                terminal_manager.request_stop_current()
            return task.cancel()
        finally:
            # Switch immediately.  The task's finally block also sets IDLE,
            # but waiting for that callback creates a race with a quick
            # ESC → Ctrl+C exit attempt on Windows.
            self._input_session.set_mode(InputMode.IDLE)

    def _busy_decision(self, text: str) -> BusyDecision:
        from agenthicc.commands.busy_policy import classify_busy_command

        return classify_busy_command(text, self._ctx.cmd_registry)

    def _phase_pools_block_handoff(self) -> bool:
        host = self._phase_subagents
        scope = host.scope if host is not None else None
        if scope is not None and (scope.batch_has_pool_call or scope.outstanding()):
            return True
        run_ids = set(self._workflow_recovery_records)
        if self._workflow_handle is not None:
            run_ids.add(self._workflow_handle.run_id)
        return self._has_outstanding_phase_pools(run_ids)

    def _live_phase_pools(self, run_id: str) -> frozenset[str]:
        """The pools a phase of run *run_id* started that are still running."""
        source = self._subagent_notices
        if source is None:
            return frozenset()
        return frozenset(
            pool.pool_id
            for pool in source.registry.handles()
            if not pool.task.done()
            and pool.phase_owner is not None
            and pool.phase_owner.run_id == run_id
        )

    def _resume_after_awaited_pools(self) -> bool:
        """Resume a run paused while its phase's subagents ran, once they have finished.

        The person paused with Esc and the pool kept running, so its results would
        otherwise wait for a ``/workflow resume`` nobody knows to type. This takes
        the same guarded path as that command, once: a resume that is refused
        leaves the run paused and says why. Returns whether a turn was started.
        """
        handle = self._workflow_handle
        if not self._pause_awaits_pools or handle is None or handle.lifecycle != "paused":
            return False
        if self._live_phase_pools(handle.run_id):
            return False
        self._pause_awaits_pools = frozenset()
        self._resume_cause = "its subagents finished"
        self._handle_workflow_resume(handle.run_id)
        started = self._agent_task is not None and not self._agent_task.done()
        if not started:
            self._resume_cause = ""
        return started

    def _phase_delivery_paused(self) -> bool:
        handle = self._workflow_handle
        return (
            handle is not None
            and handle.lifecycle in {"paused", "pausing"}
            and self._has_outstanding_phase_pools({handle.run_id})
        )

    def _has_outstanding_phase_pools(self, run_ids: set[str]) -> bool:
        source = self._subagent_notices
        if source is None or not run_ids:
            return False
        for record in source.journal.fold_subagent_pool_lifecycle():
            owner = record.get("phase_owner")
            if not isinstance(owner, dict) or owner.get("run_id") not in run_ids:
                continue
            invocation = owner.get("invocation")
            if isinstance(invocation, str) and record.get("pool_id") not in (
                source.journal.collected_phase_pools(invocation)
            ):
                return True
        return False

    def _allow_phase_pool_handoff(self) -> bool:
        source = self._subagent_notices
        live = (
            tuple(item.pool_id for item in source.registry.handles() if not item.task.done())
            if source is not None
            else ()
        )
        if not live and not self._phase_pools_block_handoff():
            return True
        detail = (
            f"live subagent pools: {', '.join(live[:4])}" if live else "outstanding phase pools"
        )
        self._ctx.app_state.conversation.notify_transient(
            f"Legacy session cannot transfer {detail} (runtime_not_hosted). "
            "Collect the outstanding pools before detaching."
        )
        return False

    def _request_background_handoff(self) -> bool:
        """``/bg``, ``/background``, ``/detach``: hand the session over.

        While a tool call runs, the handoff waits for it to finish: it happens
        at the next tool boundary, once the call's result is committed to the
        conversation, so the background worker continues from a complete
        exchange instead of an interrupted one (operator request). Otherwise
        the background service takes over at once (PRD-141).
        """
        if self._hosted_view is not None:
            return self._hosted_view.request_detach(self)
        if not self._allow_phase_pool_handoff():
            return False
        conversation = self._ctx.app_state.conversation
        task = self._agent_task
        running = conversation.running_tools()
        if running and task is not None and not task.done():
            if not self._handoff_pending:
                self._handoff_pending = True
                # A blinking row in the live region says so until the call ends.
                conversation.handoff_pending.set(True)
            return True
        return self._run_background_handoff()

    def _run_background_handoff(self) -> bool:
        from agenthicc.background import integration

        if self._handoff_pending:
            self._handoff_pending = False
            self._ctx.app_state.conversation.handoff_pending.set(False)
        return self._allow_phase_pool_handoff() and integration._handoff(self)

    @property
    def _handed_off(self) -> bool:
        """Whether this session now runs in the background service."""
        return self._background_handoff_state == "started"

    def announce_backgrounded(self, session_id: str, status: str) -> None:
        """Say that the session was handed to the background service.

        The hand-off cancels the foreground turn, which is still unwinding and writes
        its own closing rows: the confirmation waits for it, so it comes last.
        """
        self._backgrounded = (session_id, status)
        self._flush_backgrounded()

    def _flush_backgrounded(self) -> None:
        task = self._agent_task
        pending = self._backgrounded
        if pending is None or (task is not None and not task.done()):
            return
        self._backgrounded = None
        self._ctx.app_state.conversation.append_event(
            "background_handoff", {"session_id": pending[0], "status": pending[1]}
        )

    def _next_queued_message(self) -> str | None:
        """Claim the next queued message at a completed tool boundary (TUX-04 §2.6).

        The active agent loop owns the shared memory, so a message can be
        appended safely only after its tool results have been committed and
        before the loop's next model request. Every ordinary message typed
        while a turn runs, in a workflow or not, is taken here, one per tool
        call, in the order it was typed; if the turn ends first, ``advance()``
        sends what is left as the next turn. Slash commands and skills are
        routed locally instead of being sent to the model, so they always wait
        for the end of the run.
        """
        if self._handoff_pending:
            # The tool results are committed synchronously after this call
            # returns, before the loop next awaits; a handoff scheduled now
            # cancels the turn only once the exchange is complete.
            asyncio.get_running_loop().call_soon(self._run_background_handoff)
            return None
        text = self._msg_queue.claim_message()
        if text is None:
            return None
        self._ctx.app_state.conversation.append_event("user_message", {"text": text})
        return text

    def _notify_busy_rejected(self, text: str, reason: str) -> None:
        command = text.split(None, 1)[0] if text.split(None, 1) else text
        self._ctx.app_state.conversation.notification.set(
            f"⛔ Rejected while busy: {command} — {reason or 'try again after the run'}"
        )

    def _run_busy_immediate(self, text: str, decision: BusyDecision) -> None:
        """Run one approved local command through the normal route/dispatcher."""
        try:
            handled = self.route(text)
        except Exception as exc:  # noqa: BLE001
            self._ctx.app_state.conversation.notification.set(
                f"⚠ Command failed locally: {type(exc).__name__}: {exc}"
            )
            return
        if not handled:
            # A registry/plugin race cannot fall through to the LPM.
            self._ctx.app_state.conversation.notification.set(
                f"⚠ Command unavailable while busy: {decision.command_name}"
            )
            return
        self._ctx.app_state.conversation.notify_transient(f"▶ Ran now: {decision.command_name}")

    async def _request_extension_reload(self, surfaces: frozenset[ReloadSurface]) -> ReloadReport:
        report = await self._ctx.reload.reload(surfaces, reason="command")
        if "workflows" in report.published:
            registry = self._ctx.workflow_registry
            if (
                self._ctx.workflow_stack.depth == 0
                and self._ctx.workflow_stack.base_dispatch_name not in registry.names()
            ):
                self._select_base_workflow(None)
            self._ctx.mode_manager.refresh_workflow_bindings(
                registry.mode_default_map(), registry.mode_available_map()
            )
        return report

    def _describe_capability_catalog(self, registry: ToolRegistry) -> str:
        from agenthicc.agents.selection import AgentUnavailable, turn_agent
        from agenthicc.runners.agent_turn import _effective_agent_tool_names
        from agenthicc.skills.tools import SkillUseState, use_skill
        from agenthicc.workflows.stack_tools import enter_workflow

        ctx = self._ctx
        catalog = ctx.capability_catalog
        scope = self._make_workflow_tools()
        captured = catalog.current(scope)
        if captured is not None:
            return captured
        try:
            agent = turn_agent(ctx.agents_registry, ctx.app_state.agent(), ctx.cfg)
        except AgentUnavailable:
            return ""
        registry.register_many((enter_workflow, use_skill), source="builtin")
        mode = ctx.app_state.active_mode()
        names = _effective_agent_tool_names(
            agent.spec, registry, ctx.app_state, excluded_capabilities=mode.blocked_capabilities
        )
        skills = SkillUseState(
            ctx.reload.skills,
            agent=agent.spec.name,
            permissions=ctx.cfg.agents.skill_permissions_for(agent.spec.name),
        )
        return catalog.render(scope, skills.callable_skills(), names, self._last_submitted_text)

    def _handle_workflow_command(self, args: str) -> bool:
        """Handle /workflow <name> | reset | resume [run-id]."""
        name = args.strip()
        if name in {"", "stack"}:
            from rich.text import Text

            frames = self._ctx.app_state.conversation.workflow_stack()
            rows: list[str] = []
            for frame in frames:
                details: list[str] = [frame.status]
                if frame.phase is not None:
                    details.append(frame.phase)
                if name == "stack":
                    details.extend((frame.origin, frame.run_id or frame.frame_id))
                rows.append("  " * frame.depth + f"{frame.workflow_name} · " + " · ".join(details))
            self._ctx.console.print(Text("\n".join(rows) or "No active workflow."))
            return True
        if name.casefold() == "reload":
            return self.dispatch_slash("/workflows reload")
        conv = self._ctx.app_state.conversation
        action = name.split(maxsplit=2)
        if action and action[0] == "call":
            if len(action) == 3:
                self._start_workflow_call(action[1], action[2])
            else:
                conv.notify_transient("Usage: /workflow call <name> <intent>")
            return True
        if action and action[0] == "return":
            if action[1:] == ["--abandon"]:
                self._abandon_workflow_child()
            else:
                conv.notify_transient("Usage: /workflow return --abandon")
            return True
        resume_parts = name.split()
        if resume_parts and resume_parts[0] == "resume":
            run_id: str | None = None
            explicit_profile: str | None = None
            remaining = iter(resume_parts[1:])
            for token in remaining:
                if token == "--profile":
                    try:
                        if explicit_profile is not None:
                            raise ValueError
                        explicit_profile = next(remaining)
                    except (StopIteration, ValueError):
                        conv.notify_transient(
                            "⚠ Usage: /workflow resume [run-id] --profile <name|none>"
                        )
                        return True
                elif token.startswith("--profile="):
                    if explicit_profile is not None:
                        conv.notify_transient(
                            "⚠ Usage: /workflow resume [run-id] --profile <name|none>"
                        )
                        return True
                    explicit_profile = token.partition("=")[2]
                elif token.startswith("-") or run_id is not None:
                    conv.notify_transient(
                        "⚠ Usage: /workflow resume [run-id] --profile <name|none>"
                    )
                    return True
                else:
                    run_id = token
            if explicit_profile is not None and explicit_profile.casefold() == "none":
                explicit_profile = ""
            return self._handle_workflow_resume(run_id, explicit_profile=explicit_profile)
        if self._ctx.workflow_stack.depth:
            conv.notify_transient(
                "Finish or abandon the running workflow first (/workflow return --abandon)."
            )
            return True
        if name == "reset" or name.startswith("reset "):
            requested_reset_id = name.partition(" ")[2].strip() or None
            # `/workflow reset` must always clear the session-local selector.
            # Recovery records are a separate durable-run decision and must
            # not prevent the active workflow from returning to the mode
            # default.
            if requested_reset_id is None:
                self._select_base_workflow(None)
            handle = self._workflow_handle
            if requested_reset_id is not None and (
                handle is None or handle.run_id != requested_reset_id
            ):
                if handle is not None and handle.lifecycle in {"paused", "pausing"}:
                    conv.notify_transient(
                        f"⚠ '{handle.workflow_name}' is already paused. Reset it first "
                        "before selecting another workflow."
                    )
                    return True
                record = self._workflow_recovery_records.get(requested_reset_id)
                if record is None:
                    record = self._workflow_recovery_errors.get(requested_reset_id)
                if record is None:
                    conv.notify_transient(
                        f"⚠ run_not_found: no recoverable workflow with run id {requested_reset_id!r}"
                    )
                    return True
                if not record.recoverable:
                    record_authoring_disposition: str | None = None
                    if (
                        record.workflow_name == "create_workflow"
                        and record.checkpoint is not None
                        and record.checkpoint.status in {"running", "pausing", "paused", "resuming"}
                    ):
                        try:
                            record_authoring_disposition = (
                                _restore_create_workflow_authoring_from_checkpoint(
                                    record.checkpoint
                                )
                            )
                        except Exception as exc:  # noqa: BLE001
                            conv.notify_transient(
                                f"⚠ Cannot reset create_workflow run {requested_reset_id!r}; "
                                "its checkpoint is retained because canonical authoring "
                                f"recovery failed: {type(exc).__name__}: {exc}"
                            )
                            return True
                    owner_id = f"{self._workflow_owner_prefix}:{record.run_id}"
                    try:
                        discarded = self._workflow_recovery.discard(
                            record,
                            owner_id=owner_id,
                        )
                    except Exception as exc:  # noqa: BLE001
                        conv.notify_transient(
                            f"⚠ Cannot reset workflow {requested_reset_id!r}: "
                            f"{record.error_code or 'checkpoint_corrupt'}: {exc}"
                        )
                        return True
                    self._workflow_recovery_records.pop(record.run_id, None)
                    self._workflow_recovery_errors.pop(record.run_id, None)
                    self._publish_session_event(
                        "workflow_discarded",
                        {
                            "run_id": record.run_id,
                            "workflow": discarded.workflow_name,
                            "status": discarded.status,
                        },
                    )
                    authoring_notice = {
                        "restored": "; original package and trust restored",
                        "discarded": "; unfinished package discarded",
                        "committed": "; published package retained",
                    }.get(record_authoring_disposition or "", "")
                    conv.notify_transient(
                        f"↩ Workflow '{discarded.workflow_name}' reset; incompatible "
                        f"checkpoint discarded{authoring_notice}"
                    )
                    return True
                try:
                    handle = self._rehydrate_workflow_record(record, claim=True)
                    self._workflow_handle = handle
                except Exception as exc:  # noqa: BLE001
                    conv.notify_transient(
                        f"⚠ Cannot restore workflow {requested_reset_id!r}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return True
            if handle is None and self._workflow_recovery_records:
                choices = ", ".join(self._workflow_recovery_records)
                conv.notify_transient(
                    "⚠ Select a recoverable workflow explicitly before resetting: "
                    f"/workflow reset <run-id> ({choices})"
                )
                return True
            if handle is not None and handle.lifecycle in {"paused", "pausing"}:

                def reset() -> None:
                    discard_notice = self._discard_paused_workflow(handle)
                    if discard_notice is not None:
                        conv.notify_transient(
                            f"↩ Paused workflow discarded{discard_notice}; workflow reset to mode default"
                        )
                        self._select_base_workflow(None)

                self._after_workflow_pools_settle(handle, reset)
                return True
            self._select_base_workflow(None)
            conv.notify_transient("↩ Workflow reset to mode default")
            return True
        defn = self._ctx.workflow_registry.get(name)
        if defn is None:
            available = ", ".join(self._ctx.workflow_registry.names()) or "none"
            conv.notify_transient(f"⚠ Unknown workflow: {name!r}  (available: {available})")
            return True
        if (
            self._workflow_handle is not None
            and self._workflow_handle.lifecycle in {"paused", "pausing"}
            and self._workflow_handle.workflow_name != name
        ):
            conv.notify_transient(
                f"⚠ '{self._workflow_handle.workflow_name}' is paused. Resume or reset it before switching workflows."
            )
            return True
        self._select_base_workflow(defn.name)
        conv.notify_transient(f"⚡ Workflow → {name}")
        return True

    def _resolve_workflow_resume_provider(
        self,
        handle: WorkflowRunHandle,
        *,
        explicit_profile: str | None = None,
    ) -> tuple[ResumeProviderProfile, object]:
        """Resolve a checkpoint's profile before claiming or dispatching its runner."""
        from agenthicc.runners.workflow_profile import (
            resolve_resume_provider_profile,
            workflow_resume_agent_runner,
        )

        ctx = self._ctx
        selection = resolve_resume_provider_profile(
            ctx.cfg,
            saved_profile=handle.provider_profile,
            saved_binding_fingerprint=handle.provider_profile_fingerprint,
            explicit_profile=explicit_profile,
        )
        conversation_id = (
            ctx.session_conversation.conversation_id
            if ctx.session_conversation is not None
            else ctx.session_id
        )
        runner = workflow_resume_agent_runner(
            ctx.agent_runner,
            selection,
            conversation_id=conversation_id,
        )
        return selection, runner

    def _handle_workflow_resume(
        self,
        run_id: str | None,
        *,
        explicit_profile: str | None = None,
    ) -> bool:
        """Claim and resume one paused or process-interrupted workflow.

        An omitted ID selects the newest eligible durable checkpoint, then
        follows the same explicit-ID path so claims and revalidation cannot
        drift between the two command forms.
        """
        conv = self._ctx.app_state.conversation
        if self._tool_history_blocked():
            # A persisted history can be blocked at startup because a previous
            # process stopped between a tool call and its durable result. Retry
            # Agenthicc's deterministic, journal-backed repair before refusing
            # an explicit workflow resume. This never contacts the provider.
            recovery = self._repair_session_history(
                success_message="✓ Conversation history repaired; continuing workflow resume."
            )
            if not recovery.provider_ready:
                return True
        if self._agent_task is not None and not self._agent_task.done():
            conv.notify_transient("⚠ Cannot resume a workflow while another run is active")
            return True
        handle = self._workflow_handle
        stack = self._ctx.workflow_stack
        if stack.depth:
            from agenthicc.runners.workflow_recovery import match_run_id

            selected_id = stack.top.run_id
            # The same prefix rule as a top-level run (UXR-04).
            if run_id is not None and match_run_id(run_id, (selected_id,)).run_id != selected_id:
                conv.notify_transient("Resume the current child workflow or abandon it first.")
                return True
            run_id = selected_id
        if run_id is None:
            try:
                selected = self._select_latest_workflow_record()
            except Exception as exc:  # noqa: BLE001
                conv.notify_transient(
                    f"⚠ Cannot resume the latest workflow run: {type(exc).__name__}: {exc}"
                )
                return True
            if selected is not None:
                run_id = selected.run_id
                conv.notify_transient(
                    f"↻ Selected latest recoverable run '{selected.run_id}' "
                    f"({selected.workflow_name or 'workflow'} at "
                    f"{selected.current_phase or 'saved state'})"
                )
            elif self._ctx.session_conversation is not None:
                # A fresh durable scan is authoritative. Do not fall back to
                # a stale startup projection when it reports no candidate.
                self._workflow_recovery_records = {}
                handle = None

        if run_id is not None:
            # Recovery records are a discovery snapshot.  If this command is
            # selecting a run that is not the live in-memory handle, refresh
            # before resolving the ID so a second pause/resume cycle cannot
            # rehydrate an older context or a checkpoint that has since become
            # terminal.  Keep the attached handle fast-path for same-process
            # Esc pause/resume; it is already the authoritative live context.
            if handle is None or handle.run_id != run_id:
                self._refresh_workflow_recovery_records()
            if self._refuse_unresolvable_run_id(run_id):
                return True
            run_id = self._resolve_workflow_run_id(run_id)
        if run_id is not None and (handle is None or handle.run_id != run_id):
            if handle is not None and handle.lifecycle in {"paused", "pausing"}:
                conv.notify_transient(
                    f"⚠ '{handle.workflow_name}' is already paused. Resume or reset it "
                    "before selecting another workflow."
                )
                return True
            record = self._workflow_recovery_records.get(run_id)
            if record is None:
                # This also covers a run ID copied from a claim diagnostic
                # after a process handoff when the discovery snapshot did not
                # contain the exact spelling.
                self._refresh_workflow_recovery_records()
                run_id = self._resolve_workflow_run_id(run_id)
                record = self._workflow_recovery_records.get(run_id)
            if record is None:
                invalid = self._workflow_recovery_errors.get(run_id)
                if invalid is not None:
                    conv.notify_transient(
                        f"⚠ Cannot resume {run_id!r}: {invalid.error_code}: {invalid.display_error}"
                    )
                else:
                    known = sorted(self._known_workflow_run_ids())
                    available = f" Available IDs: {', '.join(known[:8])}." if known else ""
                    conv.notify_transient(
                        f"⚠ run_not_found: no recoverable workflow with run id {run_id!r}."
                        f"{available}"
                    )
                return True
            try:
                handle = self._restore_workflow_record(record)
                self._workflow_handle = handle
            except Exception as exc:  # noqa: BLE001
                conv.notify_transient(
                    f"⚠ Cannot restore workflow {run_id!r}: {type(exc).__name__}: {exc}"
                )
                return True

        if handle is None:
            candidates = self._workflow_recovery_candidates()
            if len(candidates) == 1:
                try:
                    handle = self._restore_workflow_record(candidates[0])
                    self._workflow_handle = handle
                except Exception as exc:  # noqa: BLE001
                    conv.notify_transient(
                        f"⚠ Cannot restore workflow {candidates[0].run_id!r}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return True
            elif candidates:
                choices = ", ".join(record.run_id for record in candidates[:8])
                suffix = " …" if len(candidates) > 8 else ""
                conv.notify_transient(
                    "⚠ Multiple workflows can be resumed. "
                    f"/workflow resume <run-id> ({choices}{suffix})"
                )
                return True

        if handle is None or handle.lifecycle not in {"paused", "pausing"}:
            conv.notify_transient(
                "⚠ no_recoverable_workflow: no saved workflow is available to resume. "
                "Use /workflow reset only if you want to discard the saved run."
            )
            return True
        if not handle.checkpoint_supported:
            conv.notify_transient(
                "⚠ custom_context_codec_missing: this workflow cannot safely resume its "
                "saved context; update the workflow or use /workflow reset."
            )
            return True
        definition = self._workflow_definition_for_resume(handle)
        if definition is None:
            return True
        if handle.context is None:
            conv.notify_transient(f"⚠ Workflow '{handle.workflow_name}' is not available to resume")
            return True
        from agenthicc.runners.workflow_profile import WorkflowProfileResolutionError

        try:
            provider_selection, provider_runner = self._resolve_workflow_resume_provider(
                handle,
                explicit_profile=explicit_profile,
            )
        except WorkflowProfileResolutionError as exc:
            conv.notify_transient(f"⚠ {exc}")
            return True
        except Exception as exc:  # noqa: BLE001 - profile must fail before dispatch
            conv.notify_transient(
                f"⚠ provider_profile_invalid: could not prepare workflow provider "
                f"({type(exc).__name__})."
            )
            return True
        if handle.claim_owner_id is None:
            try:
                handle.claim(f"{self._workflow_owner_prefix}:{handle.run_id}")
            except Exception as exc:  # noqa: BLE001
                from agenthicc.runners.workflow_checkpoint_store import WorkflowClaimError

                code = (
                    "run_already_claimed"
                    if isinstance(exc, WorkflowClaimError)
                    else "resume_transition_failed"
                )
                if isinstance(exc, WorkflowClaimError):
                    conv.notify_transient(
                        f"⚠ {code}: cannot claim workflow {handle.run_id!r}: {exc}"
                    )
                else:
                    conv.notify_transient(
                        f"⚠ {code}: cannot claim workflow {handle.run_id!r}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                return True
        previous_profile_state = (
            handle.provider_profile,
            handle.provider_profile_fingerprint,
            handle.provider_profile_origin,
            handle.provider_profile_history,
        )
        try:
            # Move to RESUMING before creating the task. This closes the small
            # race where Esc arrives after the command claims the run but
            # before the task reaches its first await; request_pause() can
            # then convert RESUMING to PAUSING instead of misclassifying the
            # cancellation as a failure.
            handle.select_provider_profile(
                provider_selection.profile_name,
                provider_selection.binding_fingerprint,
            )
            handle.mark_resuming()
            handle.persist_checkpoint(reason="resuming")
        except Exception as exc:  # noqa: BLE001
            (
                handle.provider_profile,
                handle.provider_profile_fingerprint,
                handle.provider_profile_origin,
                handle.provider_profile_history,
            ) = previous_profile_state
            if handle.lifecycle == "resuming":
                handle.lifecycle = "paused"
                handle.pause_requested = True
            self._release_workflow_claim(handle)
            conv.notify_transient(
                f"⚠ resume_transition_failed: cannot start workflow {handle.run_id!r}: "
                f"{type(exc).__name__}: {exc}"
            )
            return True
        context = handle.context
        assert context is not None  # validated above; narrows the runner input
        self._dispatch_workflow_resume(
            definition,
            handle,
            context,
            provider_selection=provider_selection,
            provider_runner=provider_runner,
        )
        conv.notify_transient(f"↻ Resuming workflow '{handle.workflow_name}'…")
        return True

    def _workflow_definition_for_resume(
        self, handle: WorkflowRunHandle
    ) -> type[WorkflowPlugin] | None:
        from agenthicc.workflows.checkpoint import workflow_fingerprint

        ctx = self._ctx
        definition = ctx.workflow_registry.get(handle.workflow_name)
        frame = ctx.workflow_stack.top
        if not frame.depth and not frame.awaiting_child:
            if definition is None:
                ctx.app_state.conversation.notify_transient(
                    f"⚠ Workflow '{handle.workflow_name}' is not available to resume"
                )
            return definition
        if definition is not None and workflow_fingerprint(definition) != handle.plugin_fingerprint:
            ctx.app_state.conversation.notify_transient(
                f"PLUGIN_INCOMPATIBLE: Workflow {handle.workflow_name!r} changed since it paused."
            )
            return None
        return frame.definition

    async def _handle_compact_command(self) -> None:
        """Handle /compact — compact the current session memory (PRD-119)."""
        from agenthicc.runners.session_conversation import (
            ConversationBusyError,
        )
        from agenthicc.runners.startup import StartupDependencyError

        ctx = self._ctx
        try:
            await self._await_agent_runtime()
        except StartupDependencyError as exc:
            ctx.app_state.conversation.notify_transient(f"⚠ Cannot compact: {exc}")
            return
        conversation = ctx.session_conversation
        owner_id = f"manual_compaction:{uuid.uuid4().hex}"
        acquired = False
        if conversation is not None:
            try:
                await conversation.acquire(owner_id)
                acquired = True
            except ConversationBusyError:
                ctx.app_state.conversation.notify_transient(
                    "⚠ Cannot compact while an agent turn is using the conversation"
                )
                return
        try:
            await self._compact_session_memory()
        finally:
            if acquired and conversation is not None:
                conversation.release(owner_id)

    async def _compact_session_memory(self) -> None:
        """Run compaction while owning the session conversation boundary."""
        from agenthicc.memory.compactor import compact_memory_with_result

        ctx = self._ctx
        conv = ctx.app_state.conversation
        mem = ctx.session_memory

        if mem is None or not mem._messages:
            conv.notify_transient("Nothing to compact")
            return

        transport = getattr(ctx.agent_runner, "_transport", None)
        if transport is None:
            conv.notify_transient("⚠ No transport available for compaction")
            return

        model = ctx.cfg.execution.effective_model()
        # Bound each summariser call to the model window so compacting a history
        # larger than the window map-reduces instead of overflowing (PRD-135 B).
        # The outcome is the transcript's result row (``✓ Context refreshed``
        # or ``✗ Context refresh failed``), drawn from the compaction_status event.
        await compact_memory_with_result(
            mem,
            transport,
            model=model,
            conv_store=conv,
            max_input_tokens=ctx.cfg.execution.effective_context_window(),
            usage_ledger=ctx.usage_ledger,
            session_id=ctx.session_id,
            run_id=f"compaction:{ctx.session_id}:{uuid.uuid4().hex[:12]}",
            max_completion_tokens=ctx.cfg.execution.max_completion_tokens,
            request_options=ctx.cfg.execution.turn_request_options(transport),
        )

    def _record_command_use(self, text: str) -> None:
        """Count a submitted command toward the ``/`` and ``$`` pickers' ranking."""
        from agenthicc.tui.triggers.slash_command import SlashCommandTrigger

        handler = self._ctx.trigger_registry.get(text[0])
        if isinstance(handler, SlashCommandTrigger):
            handler.record_use(text)

    def route(self, msg: str) -> bool:
        """Return True if command routing consumes *msg* locally."""
        if not msg.startswith(("/", "$")):
            return False
        # PRD-114: /workflow is handled locally — not via the command registry.
        # PRD-119: /compact likewise — needs access to session memory.
        parts = msg.split(None, 1)
        # TUX-05: the pickers rank by how often and how recently a command ran.
        self._record_command_use(msg)
        if parts[0] == "/workflow":
            return self._handle_workflow_command(parts[1] if len(parts) > 1 else "")
        if parts[0] == "/compact":
            self._tasks.start(self._handle_compact_command(), name="compact")
            return True
        command = self._ctx.cmd_registry.get(parts[0])
        if command is None and parts[0].startswith("$"):
            # Unknown dollar-prefixed text is ordinary user input, not a
            # failed command.  This also keeps literal `$...` prompts usable.
            return False
        if command is not None and command.is_skill != parts[0].startswith("$"):
            # Skills have their own `$` namespace. This guard also keeps
            # stale or manually injected slash-named skill records from
            # reintroducing the removed legacy syntax.
            return False
        if self.dispatch_slash(msg):
            # Check if a replay was requested by the command handler.
            if self._pending_replay_id:
                replay_id = self._pending_replay_id
                self._pending_replay_id = None
                if isinstance(self, TUISession):
                    self._activate_streaming_input()
                self._agent_task = asyncio.create_task(self._run_replay(replay_id), name="replay")
            return True
        cmd_name = msg.split()[0]
        if self._ctx.cmd_registry.get(cmd_name) is not None:
            self._ctx.console.print(
                f"  [dim]Command [bold]{cmd_name}[/bold] has no handler. "
                f"Add a handler in [bold].agenthicc/commands/[/bold][/dim]"
            )
        return True  # never forward slash commands to the agent

    def _start_workflow_continuation(self, text: str, *, return_key: str | None = None) -> bool:
        """Start a paused workflow with one ordinary user continuation."""
        handle = self._workflow_handle
        if handle is None:
            # Recovery discovery normally attaches the sole candidate during
            # startup.  It can still be empty here when the checkpoint was
            # written after construction, when a picker was dismissed, or
            # when this process was handed a session without an in-memory
            # handle.  An ordinary ``continue`` must resolve that durable
            # record before it is allowed to fall through to the new-run path.
            self._refresh_workflow_recovery_records()
            candidates = self._workflow_recovery_candidates()
            if len(candidates) == 1:
                try:
                    handle = self._restore_workflow_record(candidates[0])
                    self._workflow_handle = handle
                except Exception as exc:  # noqa: BLE001
                    self._ctx.app_state.conversation.notify_transient(
                        f"⚠ Cannot restore workflow {candidates[0].run_id!r}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    return True
            elif len(candidates) > 1:
                choices = ", ".join(record.run_id for record in candidates[:8])
                suffix = " …" if len(candidates) > 8 else ""
                self._ctx.app_state.conversation.notify_transient(
                    "⚠ Multiple workflows can be resumed. Choose one explicitly: "
                    f"/workflow resume for the latest, or /workflow resume <run-id> ({choices}{suffix})"
                )
                return True
            elif self._workflow_recovery_errors:
                run_id, record = next(iter(self._workflow_recovery_errors.items()))
                self._ctx.app_state.conversation.notify_transient(
                    f"⚠ Cannot resume {run_id!r}: {record.error_code}: {record.display_error}"
                )
                return True
            else:
                return False
        if handle is None or handle.lifecycle not in {"paused", "pausing"}:
            return False
        if not handle.checkpoint_supported:
            self._ctx.app_state.conversation.notify_transient(
                "⚠ This workflow does not support safe checkpoints; use /workflow reset or retry after fixing its context codec."
            )
            self._msg_queue.insert(0, text)
            return True
        definition = self._workflow_definition_for_resume(handle)
        if definition is None:
            return True
        if handle.context is None:
            self._ctx.app_state.conversation.notify_transient(
                f"⚠ Workflow '{handle.workflow_name}' is not available to resume"
            )
            return True
        from agenthicc.runners.workflow_profile import WorkflowProfileResolutionError

        try:
            provider_selection, provider_runner = self._resolve_workflow_resume_provider(handle)
        except WorkflowProfileResolutionError as exc:
            self._ctx.app_state.conversation.notify_transient(f"⚠ {exc}")
            self._msg_queue.insert(0, text)
            return True
        except Exception as exc:  # noqa: BLE001 - profile must fail before dispatch
            self._ctx.app_state.conversation.notify_transient(
                f"⚠ provider_profile_invalid: could not prepare workflow provider "
                f"({type(exc).__name__})."
            )
            self._msg_queue.insert(0, text)
            return True
        if handle.claim_owner_id is None:
            try:
                handle.claim(f"{self._workflow_owner_prefix}:{handle.run_id}")
            except Exception as exc:  # noqa: BLE001
                from agenthicc.runners.workflow_checkpoint_store import WorkflowClaimError

                code = (
                    "run_already_claimed"
                    if isinstance(exc, WorkflowClaimError)
                    else "resume_transition_failed"
                )
                if isinstance(exc, WorkflowClaimError):
                    message = f"⚠ {code}: cannot continue workflow {handle.run_id!r}: {exc}"
                else:
                    message = (
                        f"⚠ {code}: cannot continue workflow {handle.run_id!r}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                self._ctx.app_state.conversation.notify_transient(message)
                self._msg_queue.insert(0, text)
                return True
        previous_profile_state = (
            handle.provider_profile,
            handle.provider_profile_fingerprint,
            handle.provider_profile_origin,
            handle.provider_profile_history,
        )
        try:
            handle.select_provider_profile(
                provider_selection.profile_name,
                provider_selection.binding_fingerprint,
            )
            handle.mark_resuming()
            handle.persist_checkpoint(reason="resuming")
        except Exception as exc:  # noqa: BLE001
            (
                handle.provider_profile,
                handle.provider_profile_fingerprint,
                handle.provider_profile_origin,
                handle.provider_profile_history,
            ) = previous_profile_state
            if handle.lifecycle == "resuming":
                handle.lifecycle = "paused"
                handle.pause_requested = True
            self._release_workflow_claim(handle)
            self._ctx.app_state.conversation.notify_transient(
                f"⚠ resume_transition_failed: cannot continue workflow {handle.run_id!r}: "
                f"{type(exc).__name__}: {exc}"
            )
            self._msg_queue.insert(0, text)
            return True
        context = handle.context
        assert context is not None  # validated above; narrows the runner input
        turn_id = return_key or f"turn_{uuid.uuid4().hex}"
        self._dispatch_workflow_resume(
            definition,
            handle,
            context,
            provider_selection=provider_selection,
            provider_runner=provider_runner,
            continuation=text,
            turn_id=turn_id,
        )
        return True

    def advance(self, subagent_hint: bool = False, *, allow_subagent_wake: bool = True) -> None:
        """Schedule workflow returns, queued input, then a subagent wake."""
        if self._tasks.closed:
            return
        notices = self._pending_subagent_notices() if subagent_hint else ()
        if subagent_hint:
            self._subagent_hint_ids = {notice.message_id for notice in notices}
        if self._agent_task is not None and not self._agent_task.done():
            return
        self._flush_backgrounded()
        if self._agent_task is None or self._agent_task.done():
            self._apply_pending_model()
            delivery = self._ctx.workflow_stack.take_return()
            if delivery is not None:
                from agenthicc.runners.workflow_return_delivery import bind_workflow_return

                with bind_workflow_return(delivery.key):
                    text = delivery.result.as_system_block()
                    suspended = self._suspended_workflow_handles.pop(delivery.parent_frame_id, None)
                    if suspended is not None:
                        self._workflow_handle = suspended
                        self._start_workflow_continuation(text, return_key=delivery.key)
                        return
                    self._schedule_workflow_turn(text, "workflow-return", key=delivery.key)
                    return
            self._refresh_workflow_mode()
        if self._handoff_pending:
            # The turn ended before another tool boundary: hand off now.
            self._run_background_handoff()
            return
        if self._resume_after_awaited_pools():
            return
        if self._phase_delivery_paused():
            self._pending_subagent_notices()
            return
        notice_kept = False
        while self._msg_queue:
            msg = self._msg_queue.pop(0).strip()
            if not msg:
                continue
            # The registry can be reloaded while text is waiting. Reclassify
            # before release so a newly rejected command is not executed from
            # stale metadata, and report removed slash commands explicitly.
            decision = self._busy_decision(msg)
            if decision.policy.value == "reject":
                self._notify_busy_rejected(msg, decision.reason)
                notice_kept = True
                continue
            token = msg.split(None, 1)[0]
            if token.startswith("/") and self._ctx.cmd_registry.get(token) is None:
                self._ctx.app_state.conversation.notify_transient(
                    f"⚠ Queued command no longer exists: {token}"
                )
                notice_kept = True
                continue
            if self.route(msg):
                if self._agent_task is not None and not self._agent_task.done():
                    return
                continue
            if self._tool_history_blocked():
                self._notify_tool_history_recovery()
                notice_kept = True
                continue
            self._ctx.app_state.conversation.notification.set(None)
            self._ctx.app_state.conversation.append_event("user_message", {"text": msg})
            if self._start_workflow_continuation(msg):
                return
            turn_id = f"turn_{uuid.uuid4().hex}"
            self._publish_session_event(
                "turn_queued", {"text": msg, "client_id": "tui"}, turn_id=turn_id
            )
            self._activate_streaming_input()
            self._agent_task = asyncio.create_task(
                self.agent_task_body(msg, turn_id=turn_id), name="agent-turn"
            )
            return
        if allow_subagent_wake and self._schedule_subagent_wake(notices):
            return
        if not notice_kept:
            self._ctx.app_state.conversation.notification.set(None)

    # ── subagent notices and wake scheduling ──────────────────────────────────

    def _install_subagent_notices(self) -> JournalNoticeSource | None:
        from agenthicc.memory.journaled import JournaledShortTermMemory
        from agenthicc.subagents.communication import registry_for_session
        from agenthicc.subagents.delivery import JournalNoticeSource

        conversation = self._ctx.session_conversation
        if conversation is None or not isinstance(conversation.memory, JournaledShortTermMemory):
            return None
        if (
            self._subagent_notices is not None
            and self._subagent_notices.journal is conversation.journal
        ):
            return self._subagent_notices
        registry = registry_for_session(self._ctx.session_id, self._ctx.app_state.conversation)
        registry.on_terminal(self._hint_subagent_activity)
        registry.on_activity(self._hint_subagent_activity)
        self._subagent_notices = JournalNoticeSource(
            conversation.journal, registry, terminals=self._ctx.terminal_manager
        )
        return self._subagent_notices

    def _install_phase_subagents(self) -> PhaseSubagentHost | None:
        from agenthicc.runners.workflow_phase_subagents import PhaseSubagentHost

        source = self._install_subagent_notices()
        if source is None:
            return None
        if self._phase_subagents is None or self._phase_subagents.notices is not source:
            self._phase_subagents = PhaseSubagentHost(
                source, self._ctx.app_state.conversation, self._subagent_boundary_ready
            )
        return self._phase_subagents

    def _pending_subagent_notices(self) -> tuple[PendingNotice, ...]:
        source = self._subagent_notices
        if source is None:
            return ()
        notices = source.claim()
        running = sum(
            handle.backgrounded and not handle.task.done() for handle in source.registry.handles()
        )
        conv = self._ctx.app_state.conversation
        conv.subagent_background_running.set(running)
        conv.subagent_finished_pending.set(sum(notice.kind == "worker" for notice in notices))
        handle = self._workflow_handle
        if (
            handle is not None
            and handle.lifecycle == "paused"
            and self._has_outstanding_phase_pools({handle.run_id})
        ):
            conv.phase_subagent_wait.set("phase subagent delivery paused")
        elif conv.phase_subagent_wait() == "phase subagent delivery paused":
            conv.phase_subagent_wait.set("")
        timer = self._subagent_reconciler
        if (
            not running
            and not notices
            and timer is not None
            and timer is not asyncio.current_task()
        ):
            timer.cancel()
        return notices

    def _hint_subagent_activity(self) -> None:
        if self._tasks.closed:
            return
        self._notify_subagent_turn_input()
        context = self._subagent_scheduler_context
        asyncio.get_running_loop().call_soon(self.advance, True, context=context.copy())
        self._ensure_subagent_reconciliation()

    def _ensure_subagent_reconciliation(self) -> None:
        if not self._tasks.closed and (
            self._subagent_reconciler is None or self._subagent_reconciler.done()
        ):
            self._subagent_reconciler = self._subagent_scheduler_context.run(
                self._tasks.start, self._watch_subagent_wakes(), name="subagent-wake-reconcile"
            )

    def _stop_subagent_wakes(self) -> None:
        if self._subagent_notices is not None:
            self._subagent_notices.registry.on_terminal(None)
            self._subagent_notices.registry.on_activity(None)
        if self._subagent_reconciler is not None:
            self._subagent_reconciler.cancel()

    async def _watch_subagent_wakes(self) -> None:
        while self._subagent_notices is not None:
            source = self._subagent_notices
            if not source.has_pending() and not any(
                handle.backgrounded and not handle.task.done()
                for handle in source.registry.handles()
            ):
                return
            await _sleep_for_subagent_reconciliation(_SUBAGENT_RECONCILE_INTERVAL_S)
            self.reconcile_subagent_wakes()

    def reconcile_subagent_wakes(self) -> None:
        """Rescan the durable notices after an idle or timed transition."""
        self._notify_subagent_turn_input()
        self.advance()

    def _subagent_boundary_ready(self) -> bool:
        return (
            not self._handoff_pending and not self._handed_off and not self._tool_history_blocked()
        )

    def _pending_subagent_turn_input(self) -> TurnInputReason | None:
        if any(item.joins_turn for item in self._msg_queue.items()):
            return "user_input"
        default_source = self._subagent_notices
        host = self._phase_subagents
        source = host.active_source if host is not None and host.active_source else default_source
        if source is not None and self._subagent_boundary_ready() and source.has_pending():
            return "notice"
        return None

    def _notify_subagent_turn_input(self) -> None:
        if self._phase_subagents is not None:
            self._phase_subagents.hint()
        if self._subagent_input_listeners and (reason := self._pending_subagent_turn_input()):
            for listener in tuple(self._subagent_input_listeners):
                listener(reason)

    def _subscribe_subagent_turn_input(
        self, listener: Callable[[TurnInputReason], None]
    ) -> Callable[[], None]:
        if reason := self._pending_subagent_turn_input():
            listener(reason)
        self._subagent_input_listeners.add(listener)
        return lambda: self._subagent_input_listeners.discard(listener)

    def _schedule_subagent_wake(self, notices: tuple[PendingNotice, ...]) -> bool:
        from time import time

        from agenthicc.subagents.delivery import wake_turn_key

        notices = notices or self._pending_subagent_notices()
        conv = self._ctx.app_state.conversation
        handle = self._workflow_handle
        if (
            not notices
            or self._subagent_resume_pending
            or conv.subagent_wake_paused()
            or not self._loop_is_idle()
            or not self._subagent_boundary_ready()
            or self._ctx.workflow_stack.top.status != "running"
            or (handle is not None and handle.lifecycle in {"paused", "pausing"})
            or bool(self._workflow_recovery_records)
        ):
            return False
        for notice in notices:
            if notice.message_id not in self._subagent_hint_ids:
                self._subagent_wake_recoveries += 1
                log.info(
                    "subagent_wake_recovered pool=%s age_s=%.3f",
                    notice.pool_id,
                    max(0.0, time() - notice.recorded_at),
                )
        key = wake_turn_key(notice.message_id for notice in notices)
        self._subagent_wake_active = True
        self._schedule_workflow_turn(
            notices[0].text,
            "subagent-worker",
            key=key,
            wake_ids=frozenset(notice.message_id for notice in notices),
        )
        return True

    def _deliver_completed_background_subagents(
        self, wake_ids: frozenset[str] = frozenset()
    ) -> int:
        """Append and acknowledge pending notices while this turn owns memory."""
        from agenthicc.memory.journaled import JournaledShortTermMemory
        from agenthicc.subagents.delivery import deliver_notices

        source = self._install_subagent_notices()
        conversation = self._ctx.session_conversation
        if source is None or conversation is None or self._tool_history_blocked():
            return 0
        memory = conversation.memory
        if not isinstance(memory, JournaledShortTermMemory):
            return 0
        notices = self._pending_subagent_notices()
        if wake_ids:
            notices = tuple(notice for notice in notices if notice.message_id in wake_ids)
        deliver_notices(notices, memory, self._ctx.app_state.conversation)
        self._subagent_hint_ids.difference_update(notice.message_id for notice in notices)
        self._pending_subagent_notices()
        return len(notices)

    # ── agent turn plumbing ───────────────────────────────────────────────────

    async def run_turn(
        self, text: str, resume: object | None = None, *, wake_key: str | None = None
    ) -> None:
        """Dispatch one user message: workflow or direct agent turn.

        *resume* (a PRD-129 ``ResumePlan``) re-drives an interrupted direct turn
        with its original turn id and a ledger seeded with the tools that already
        ran, so completed side effects are replayed rather than repeated.
        """
        from agenthicc.tui.input.unified_session import InputMode

        ctx = self._ctx

        if self._tool_history_blocked():
            self._notify_tool_history_recovery()
            return

        stack = ctx.workflow_stack
        frame = stack.top
        if frame.depth and frame.status != "running":
            self._ctx.app_state.conversation.notify_transient(
                "Resume or abandon the paused workflow first."
            )
            return

        self._input_session.set_mode(InputMode.STREAMING)
        ctx.approval_svc.reset_turn_memory()

        if self._pending_skill_body and wake_key is None:
            text = self._pending_skill_body.pop() + "\n\n" + text

        base_name = stack.base_dispatch_name
        _plugin_cls = (
            frame.definition
            if frame.depth
            else (ctx.workflow_registry.get(base_name) if base_name else None)
        )

        if wake_key is not None:
            _plugin_cls = None
        _timeout = ctx.cfg.execution.turn_timeout_s
        # PRD-126 gap 11: a turn-timeout deadline so retries are not scheduled
        # when there is no meaningful budget left before asyncio.wait_for fires.
        import time as _time

        _deadline = (_time.monotonic() + _timeout) if (_timeout and _timeout > 0) else None

        async def _run_inner() -> None:
            if _plugin_cls is not None:
                import dataclasses as _dc

                from agenthicc.workflows.plugin import WorkflowContext

                if frame.depth:
                    await ctx.processor.flush_events()
                required_phases = tuple(
                    phase
                    for phase in _plugin_cls.required_startup_phases
                    if isinstance(phase, str) and phase
                )
                if required_phases:
                    startup = ctx.startup
                    if startup is None:
                        raise RuntimeError(
                            "workflow declares startup dependencies but readiness is unavailable"
                        )
                    for phase in required_phases:
                        _prepare_startup_dependency(ctx, phase)
                    await startup.wait_for(*required_phases)

                _phase_specs = _plugin_cls.phases
                # A missing in-memory handle is not proof that a session has
                # no workflow to recover.  Refresh durable records at this
                # boundary and block the implicit new-run branch whenever a
                # recoverable or diagnostic record exists.  This is the last
                # guard against a transient provider failure becoming a fresh
                # INIT run when the user types an ordinary continuation.
                if (
                    self._workflow_handle is None
                    or self._workflow_handle.workflow_name != _plugin_cls.name
                ):
                    self._refresh_workflow_recovery_records()
                    ancestors = {parent.run_id for parent in stack.ancestry(frame.frame_id)}
                    records = [
                        record
                        for record in self._workflow_recovery_records.values()
                        if record.run_id not in ancestors
                    ]
                    if records:
                        if len(records) == 1:
                            record = records[0]
                            self._ctx.app_state.conversation.notify_transient(
                                f"⚠ Workflow '{record.workflow_name}' can be resumed at "
                                f"{record.current_phase or 'its saved state'}; use "
                                f"/workflow resume {record.run_id}."
                            )
                        else:
                            choices = ", ".join(record.run_id for record in records[:8])
                            suffix = " …" if len(records) > 8 else ""
                            self._ctx.app_state.conversation.notify_transient(
                                "⚠ Multiple workflows can be resumed. "
                                f"/workflow resume for the latest, or /workflow resume <run-id> ({choices}{suffix})"
                            )
                        return
                    errors = [
                        (run_id, record)
                        for run_id, record in self._workflow_recovery_errors.items()
                        if run_id not in ancestors
                    ]
                    if errors:
                        run_id, record = errors[0]
                        self._ctx.app_state.conversation.notify_transient(
                            f"⚠ Cannot resume {run_id!r}: {record.error_code}: "
                            f"{record.display_error}"
                        )
                        return
                if (
                    self._workflow_handle is None
                    or self._workflow_handle.workflow_name != _plugin_cls.name
                ):
                    from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
                    from agenthicc.runners.workflow_handle import WorkflowRunHandle

                    session_conversation = ctx.session_conversation
                    if session_conversation is not None:
                        from agenthicc.config import AgenthiccConfig
                        from agenthicc.runners.workflow_profile import provider_profile_fingerprint

                        provider_profile = ctx.cfg.execution.profile
                        profile_fingerprint = (
                            provider_profile_fingerprint(ctx.cfg, provider_profile)
                            if isinstance(ctx.cfg, AgenthiccConfig)
                            else ""
                        )
                        new_handle = WorkflowRunHandle.create(
                            run_id=frame.run_id if frame.depth else uuid.uuid4().hex,
                            frame_id=frame.frame_id,
                            parent_run_id=(
                                parent.run_id
                                if frame.depth
                                and (parent := ctx.workflow_stack.frames[-2]).awaiting_child
                                else None
                            ),
                            origin=frame.origin,
                            workflow=_plugin_cls,
                            conversation=session_conversation,
                            intent=text,
                            checkpoint_store=WorkflowCheckpointStore(ctx.session_id),
                            browser_manager=ctx.browser_manager,
                            provider_profile=provider_profile,
                            provider_profile_fingerprint=profile_fingerprint,
                            workspace_root=str(
                                getattr(ctx.workspace_scope, "primary_root", "") or ""
                            ),
                        )
                        self._workflow_handle = new_handle
                        bootstrap = WorkflowContext(
                            intent=text,
                            run_id=new_handle.run_id,
                            workflow_name=_plugin_cls.name,
                            current_phase=(_phase_specs[0].name if _phase_specs else None),
                        )
                        new_handle.attach_bootstrap_context(bootstrap)
                        new_handle.claim(f"{self._workflow_owner_prefix}:{new_handle.run_id}")
                        if _phase_specs:
                            new_handle.update_phase(_phase_specs[0].name, 0, 0)
                        else:
                            new_handle.save_checkpoint(reason="started")
                        initializer = _plugin_cls.create_initial_context
                        if callable(initializer):
                            initial_context = initializer(
                                text,
                                new_handle.run_id,
                                ctx.session_memory,
                            )
                            if initial_context is not None:
                                new_handle.attach_context(initial_context)
                                if _phase_specs:
                                    new_handle.update_phase(_phase_specs[0].name, 0, 0)
                # PRD-116: build per-workflow params from merged TOML/CLI/env
                # config only after a durable identity exists.
                _wf_params = frame.params or _plugin_cls.build_params(
                    ctx.cfg.workflows.get(_plugin_cls.name, {})
                )
                _wf_config = _dc.replace(
                    self._wf_config_base,
                    completed_turns=self._turn_count,
                    params=_wf_params,
                    workflow_handle=self._workflow_handle,
                    phase_subagents=self._install_phase_subagents(),
                    session_memory=ctx.session_memory,
                    terminal_wait_policies={
                        phase.name: phase.terminal_wait_policy
                        for phase in _phase_specs
                        if hasattr(phase, "name") and hasattr(phase, "terminal_wait_policy")
                    },
                    startup=ctx.startup,
                    required_startup_phases=required_phases,
                )
                # Plugin owns runner construction — no name-based branching.
                _wf_runner = _plugin_cls.build_runner(_wf_config, ctx.mode_manager)
                from agenthicc.runners.agent_turn_context import bind_turn_notices

                with bind_turn_notices(None, self._subscribe_subagent_turn_input):
                    if self._workflow_handle is not None:
                        from agenthicc.runners.workflow_execution_context import (
                            bind_workflow_execution,
                        )

                        with bind_workflow_execution(
                            self._workflow_handle.run_id,
                            policy=frame.policy if frame.depth else None,
                            model_request=frame.model_request(),
                        ):
                            _runner_result = await _wf_runner.run(text)
                    else:
                        _runner_result = await _wf_runner.run(text)
                self._record_returned_workflow_result(_runner_result)
                self._finalize_returned_workflow(_runner_result)
                await self._finish_workflow_frame(_runner_result, _plugin_cls)
                # PRD-155: workflow-bound runs return to Safe after success.
                _wf_result = ctx.app_state.workflow_run()
                if (
                    not frame.depth
                    and _wf_result is not None
                    and getattr(_wf_result, "status", None) == "complete"
                    and ctx.app_state.active_mode().default_workflow is not None
                ):
                    ctx.mode_manager.set_by_name("Safe")
                    ctx.app_state.conversation.notification.set(
                        "✓ Workflow complete — switched to Safe mode"
                    )
                if self._workflow_handle is not None and self._workflow_handle.lifecycle in {
                    "complete",
                    "failed",
                    "discarded",
                }:
                    self._workflow_handle = None
            else:
                # PRD-126: direct (non-workflow) turns are retried at the
                # _run_agent_turn boundary inside AgentTurnRunner itself, so no
                # retry wrapper is needed here.
                from agenthicc.agents.selection import AgentUnavailable, turn_agent

                try:
                    agent = turn_agent(ctx.agents_registry, ctx.app_state.agent(), ctx.cfg)
                except AgentUnavailable as exc:
                    # Before any provider call: never another agent silently.
                    ctx.app_state.conversation.append_event("error", {"message": f"⚠ {exc}"})
                    return
                from agenthicc.runners.session_tools import session_tools

                await _run_agent_turn(
                    text,
                    ctx.agent_runner,
                    ctx.processor,
                    session_memory=ctx.session_memory,
                    conversation_id=ctx.session_id,
                    max_agent_turns=agent.max_agent_turns,
                    conv_store=ctx.app_state.conversation,
                    app_state=ctx.app_state,
                    exec_cfg=agent.exec_cfg,
                    skills=ctx.reload.skills,
                    skill_permissions=ctx.cfg.agents.skill_permissions_for(agent.spec.name),
                    mention_cache=ctx.mention_cache,
                    extra_tools=list(session_tools(ctx)),
                    tool_surface=ctx.reload.tools,
                    mcp_registry=ctx.mcp_registry,
                    active_agent=agent.spec.name,
                    agent_spec=agent.spec,
                    agents_registry=ctx.agents_registry,
                    subagent_registry=ctx.subagent_registry,
                    agent_config=ctx.cfg,
                    instructions=ctx.cfg.instructions,
                    completed_turns=self._turn_count,
                    approval_svc=ctx.approval_svc,
                    workspace_access=ctx.workspace_access,
                    memory_router=ctx.memory_router,
                    semantic_index=ctx.semantic_index,
                    retry_deadline_monotonic=_deadline,
                    resume_turn_id=getattr(resume, "turn_id", None),
                    resume_ledger=getattr(resume, "ledger", None),
                    next_queued_message=self._next_queued_message,
                    live_effort=self._live_effort,
                    usage_ledger=ctx.usage_ledger,
                    browser_manager=ctx.browser_manager,
                    subagent_wake_key=wake_key,
                )

        try:
            if _timeout and _timeout > 0:
                await asyncio.wait_for(_run_inner(), timeout=_timeout)
            else:
                await _run_inner()
        except TimeoutError:
            from agenthicc.workflows.stack_tools import current_workflow_tools

            workflow_tools = current_workflow_tools()
            if workflow_tools is not None and workflow_tools.take_pending() is not None:
                ctx.app_state.conversation.append_event(
                    "system", {"text": "The pending workflow call was dropped when the turn ended."}
                )
            if self._workflow_handle is not None:
                self._fail_workflow_run(
                    f"TimeoutError: Turn timed out after {_timeout:.0f}s",
                    kind="timeout",
                )
            ctx.app_state.conversation.close_turn(
                error=(
                    f"TimeoutError: Turn timed out after {_timeout:.0f}s — "
                    "the agent or a tool may be stuck on a slow network call."
                )
            )
        finally:
            self._input_session.set_mode(InputMode.IDLE)
            self._turn_count += 1
            # PRD-129 Phase 2: no per-turn snapshot save — the JournaledShortTermMemory
            # already fsync'd every transition durably as it happened.

    async def agent_task_body(
        self,
        text: str,
        resume: object | None = None,
        turn_id: str | None = None,
        *,
        wake_ids: frozenset[str] = frozenset(),
    ) -> None:
        """Wrap run_turn with error handling; advance queue on completion."""
        from agenthicc.tui.input.unified_session import InputMode
        from agenthicc.workflows.stack_tools import WorkflowHandoff, bind_workflow_tools

        conv = self._ctx.app_state.conversation
        turn_failed = False
        turn_cancelled = False
        workflow_paused = False
        conversation = self._ctx.session_conversation
        owner_id = turn_id or f"activity_{uuid.uuid4().hex}"
        acquired = False
        workflow_tools = self._make_workflow_tools()
        conv.begin_activity()
        if turn_id is not None:
            self._publish_session_event(
                "turn_started",
                {"tool_surface_generation": self._ctx.reload.tools.current().generation},
                turn_id=turn_id,
            )
        try:
            # Optional MCP startup is deferred until after the first TUI frame,
            # but an agent turn that can see MCP tools must wait for the
            # catalog readiness boundary before building its tool schema.
            startup = self._ctx.startup
            if startup is not None:
                from agenthicc.runners.startup import StartupDependencyError

                if startup.report("extensions").state.value != "not_started":
                    try:
                        await startup.wait_for("extensions")
                    except StartupDependencyError:
                        # Project extensions are optional. A failed scan must
                        # not prevent built-in tools and direct local turns;
                        # the failed phase remains visible in /startup.
                        conv.notify_transient(
                            "⚠ Optional extensions unavailable; using built-in tools"
                        )
            mcp_manager = self._ctx.mcp_manager
            if startup is not None and mcp_manager is not None:
                # An optional MCP catalog may still be loading or may have
                # failed. Local tools remain usable in both cases. Only the
                # explicitly configured, auto-connected required servers are
                # a dependency of a turn that publishes the MCP catalog.
                required_servers = mcp_manager.required_auto_connect_servers
                if required_servers:
                    try:
                        await startup.wait_for("mcp")
                    except StartupDependencyError as exc:
                        # The background boundary intentionally converts
                        # failures to a visible degraded report. Rehydrate
                        # the manager's established typed error at the
                        # operation boundary so callers retain the pre-176
                        # required-MCP contract.
                        failures = mcp_manager.required_failures
                        if isinstance(failures, dict) and failures:
                            from agenthicc.tools.mcp_manager import (
                                McpRequiredServerError,
                            )

                            raise McpRequiredServerError(failures) from exc
                        raise
            await self._await_agent_runtime()
            if conversation is not None:
                await conversation.acquire(owner_id)
                acquired = True
            if resume is None:
                delivered = self._deliver_completed_background_subagents(wake_ids)
                if wake_ids and not delivered:
                    return
            from agenthicc.runners.agent_turn_context import (
                bind_background_task_owner,
                bind_turn_notices,
            )

            with (
                bind_background_task_owner(self._tasks, interactive=True),
                bind_turn_notices(
                    self._subagent_notices,
                    self._subscribe_subagent_turn_input,
                    can_deliver=self._subagent_boundary_ready,
                ),
                bind_workflow_tools(workflow_tools),
            ):
                if wake_ids:
                    await self.run_turn(text, wake_key=turn_id)
                else:
                    await self.run_turn(text, resume=resume)
        except WorkflowHandoff:
            try:
                self._suspend_workflow_for_child()
            except (OSError, ValueError) as exc:
                turn_failed = True
                self._fail_workflow_run(str(exc), kind="checkpoint_storage")
        except asyncio.CancelledError:
            turn_cancelled = True
            handle = self._workflow_handle
            if handle is not None and handle.is_pause_requested():
                workflow_paused = True
                await self._finalize_workflow_pause(handle)
            elif handle is not None and handle.lifecycle in {"running", "resuming", "pausing"}:
                self._fail_workflow_run(
                    "cancelled", kind="user_cancelled", announce=not self._handed_off
                )
            # close_turn() is idempotent — inner layers may have already called it.
            # A turn cancelled by a successful hand-off was not interrupted: the
            # work goes on in the background (it says so after this turn's rows).
            conv.close_turn(interrupted=not self._handed_off)
            self._input_session.set_mode(InputMode.IDLE)
        except Exception as exc:  # noqa: BLE001 - surface unexpected turn failures in the UI
            turn_failed = True
            error = _fmt_exc(exc)
            error_event_id = getattr(exc, "_agenthicc_error_event_id", None)
            # Workflow startup can fail before an agent turn exists. Publish
            # that failure explicitly instead of silently returning to idle.
            if self._workflow_handle is not None:
                self._fail_workflow_run(
                    error,
                    kind=_workflow_failure_kind(exc),
                    error_event_id=error_event_id,
                )
            elif conv.is_turn_active:
                conv.close_turn(error=error)
            else:
                conv.append_event("error", {"message": error}, event_id=error_event_id)
            self._input_session.set_mode(InputMode.IDLE)
        finally:
            conv.end_activity()
            if turn_failed or turn_cancelled:
                self._pause_workflow_child()
            if acquired and conversation is not None:
                conversation.release(owner_id)
            if turn_id is not None:
                turn_event = (
                    "turn_paused"
                    if workflow_paused
                    else "turn_cancelled"
                    if turn_cancelled
                    else "turn_failed"
                    if turn_failed
                    else "turn_completed"
                )
                self._publish_session_event(
                    turn_event,
                    turn_id=turn_id,
                )
            self._agent_task = None
            if wake_ids:
                self._subagent_wake_active = False
            pending = workflow_tools.take_pending()
            if pending is not None and (turn_cancelled or turn_failed or workflow_paused):
                conv.append_event(
                    "system", {"text": "The pending workflow call was dropped when the turn ended."}
                )
                pending = None
            if pending is None or not self._launch_workflow_call(pending):
                if wake_ids and turn_failed:
                    self._ensure_subagent_reconciliation()
                    self.advance(allow_subagent_wake=False)
                else:
                    self.advance()

    async def _finalize_workflow_pause(self, handle: WorkflowRunHandle) -> None:
        """Persist a paused workflow only after the runner has unwound."""
        from agenthicc.kernel import Event

        conv = self._ctx.app_state.conversation
        try:
            # Save while PAUSING first so an unsupported custom context fails
            # closed without falsely advertising a resumable PAUSED state.
            handle.save_checkpoint(reason="escape")
            handle.mark_paused(reason="escape")
            checkpoint = handle.save_checkpoint(reason="escape")
            await self._ctx.processor.emit(
                Event.create(
                    "WorkflowRunPaused",
                    {
                        "run_id": handle.run_id,
                        "workflow_name": handle.workflow_name,
                        "phase_name": handle.current_phase,
                        "conversation_cursor": checkpoint.conversation_cursor,
                    },
                )
            )
            await self._ctx.processor.emit(
                Event.create(
                    "WorkflowCheckpointSaved",
                    {
                        "run_id": handle.run_id,
                        "workflow_name": handle.workflow_name,
                        "revision": checkpoint.revision,
                        "reason": "escape",
                    },
                )
            )
            self._publish_session_event(
                "workflow_resume_paused",
                {
                    "run_id": handle.run_id,
                    "workflow": handle.workflow_name,
                    "phase": handle.current_phase or "",
                    "revision": checkpoint.revision,
                },
            )
            # The pause row itself was printed when the handle became paused
            # (``_announce_workflow_lifecycle``).
            # Keep the picker/explicit-ID index aligned with the checkpoint
            # just written.  The index is intentionally best-effort; the next
            # explicit resume also reloads the store, so a projection failure
            # must not turn a durable pause into a user-visible failure.
            try:
                self._refresh_workflow_recovery_records()
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            handle.finalize_failure(
                f"workflow pause checkpoint failed: {type(exc).__name__}: {exc}",
                kind="checkpoint_storage",
            )
            self._publish_session_event(
                "workflow_pause_failed",
                {
                    "run_id": handle.run_id,
                    "workflow": handle.workflow_name,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
            conv.notify_transient(f"⚠ Workflow pause could not be checkpointed: {exc}")
            if handle.lifecycle in {"complete", "failed", "discarded"}:
                self._release_workflow_claim(handle)
                if self._workflow_handle is handle:
                    self._workflow_handle = None
        finally:
            self._pause_workflow_child()

    async def handle_send(self, cmd: SendMessageCommand) -> None:
        """Route user message: slash → command dispatcher, text → agent."""
        text = cmd.text.strip()
        source_value = vars(cmd).get("source", "user")
        source = source_value if isinstance(source_value, str) and source_value else "user"
        if not text:
            return
        if source == "user":
            self._subagent_resume_pending = False
            self._ctx.app_state.conversation.subagent_wake_paused.set(False)
        if text.startswith("/") and text.split(maxsplit=1)[0] in _BACKGROUND_HANDOFF_COMMANDS:
            # A handoff must run even while a turn is active.
            self.dispatch_slash(text)
            return
        # A prompt the user types and the provider cannot accept is refused before
        # it can be queued behind the loading runtime (TUX-03 §2.3). A scheduled
        # ``/loop`` prompt is not: it fails as a turn, without opening a picker
        # every interval.
        if source == "user" and self._blocked_by_credentials(text):
            return
        # TUISession emits user_message before opening the agent turn, so the
        # event is not owned by a ConversationTurn; remember the accepted input
        # for /background.
        self._background_intent = text

        # Keep the latest accepted natural-language intent available to the
        # background control plane even if it was submitted while another run
        # was still active and therefore entered the FIFO queue.
        if source == "user" and not text.startswith(("/", "$")):
            self._last_submitted_text = text

        if self._runtime_loading() or (self._agent_task and not self._agent_task.done()):
            decision = self._busy_decision(text)
            if decision.policy.value in {"immediate-read-only", "immediate-control"}:
                self._run_busy_immediate(text, decision)
                return
            if decision.policy.value == "reject":
                self._notify_busy_rejected(text, decision.reason)
                return
            # Shown above the composer. A message joins the running turn at its
            # next tool call, as in Claude Code, or starts the next turn if this
            # one ends first; a turn (and a workflow run) can last for hours, so
            # waiting for its end would leave the message unread all that time.
            # A command or skill is routed locally and waits for the end.
            self._msg_queue.append(text)
            if self._runtime_loading():
                from agenthicc.tui.theme import glyphs

                # The queue row shows the message; say why it is waiting.
                self._ctx.app_state.conversation.notify_transient(
                    f"Queued until loading agent runtime finishes{glyphs().ellipsis}",
                    duration=4.0,
                )
            return

        if isinstance(self, TUISession) and not text.startswith(("/", "$")):
            if self._phase_delivery_paused():
                self._msg_queue.append(text)
                self._ctx.app_state.conversation.notify_transient(
                    "Queued for the paused phase. Use /workflow resume to continue."
                )
                return

        if (
            isinstance(self, TUISession)
            and not text.startswith(("/", "$"))
            and self._start_workflow_continuation(text)
        ):
            self._ctx.app_state.conversation.append_event(
                "user_message", {"text": text, "source": source}
            )
            return

        if self.route(text):
            if self._pending_skill_body:
                body = self._pending_skill_body.pop()
                self._ctx.app_state.conversation.append_event(
                    "user_message", {"text": text, "source": source}
                )
                turn_id = f"turn_{uuid.uuid4().hex}"
                publish_event = getattr(self, "_publish_session_event", None)
                if callable(publish_event):
                    publish_event(
                        "turn_queued",
                        {"text": body, "client_id": "tui", "source": source},
                        turn_id=turn_id,
                    )
                    task = self.agent_task_body(body, turn_id=turn_id)
                else:
                    task = self.agent_task_body(body)
                if isinstance(self, TUISession):
                    self._activate_streaming_input()
                self._agent_task = asyncio.create_task(task, name="agent-turn")
            return
        self._ctx.app_state.conversation.append_event(
            "user_message", {"text": text, "source": source}
        )
        turn_id = f"turn_{uuid.uuid4().hex}"
        publish_event = getattr(self, "_publish_session_event", None)
        if callable(publish_event):
            publish_event(
                "turn_queued",
                {"text": text, "client_id": "tui", "source": source},
                turn_id=turn_id,
            )
            task = self.agent_task_body(text, turn_id=turn_id)
        else:
            task = self.agent_task_body(text)
        if isinstance(self, TUISession):
            self._activate_streaming_input()
        self._agent_task = asyncio.create_task(task, name="agent-turn")

    def handle_interrupt(self, cmd: InterruptAgentCommand) -> None:
        """Cancel, or cooperatively pause, the current agent task."""
        # Cancellation may happen before the agent's ``turn_complete`` event
        # is delivered.  Flush the appender first so a collapsed tool group is
        # committed to the scroll buffer rather than stranded in the live
        # footer while the task unwinds.
        self._workspace.flush_scroll()
        handle = self._workflow_handle
        if (
            getattr(cmd, "disposition", "cancel") == "pause"
            and handle is not None
            and handle.lifecycle in {"running", "resuming"}
        ):
            handle.request_pause()
            self._ctx.app_state.conversation.notify_transient(
                f"⏸ Pausing workflow '{handle.workflow_name}'…"
            )
        self._cancel_active_task()

    # ── workflow resume (PRD-94) ──────────────────────────────────────────────

    async def _run_replay(self, session_id: str) -> None:
        """Replay a historical session's conversation through the render pipeline."""
        from agenthicc.tui.input.unified_session import InputMode
        from agenthicc.tui.runtime.replay import ConversationReplayer

        ctx = self._ctx

        # Enter Replay mode — blocks all tool capabilities during replay.
        prior_mode = ctx.app_state.active_mode()
        ctx.mode_manager.set_internal_by_name("Replay")
        self._input_session.set_mode(InputMode.STREAMING)

        try:
            replayer = ConversationReplayer(
                session_id=session_id,
                conv_store=ctx.app_state.conversation,
                mode_manager=ctx.mode_manager,
            )
            await replayer.run()
        except (asyncio.CancelledError, KeyboardInterrupt):
            ctx.app_state.conversation.notification.set("⏮ Replay cancelled.")
            raise
        except Exception as exc:  # noqa: BLE001 - report replay failures in the session UI
            ctx.app_state.conversation.notification.set(f"⏮ Replay error: {exc}")
        finally:
            ctx.mode_manager.restore(prior_mode)
            self._input_session.set_mode(InputMode.IDLE)
            self._agent_task = None
            self.advance()

    def _notify_incomplete_workflow(self) -> None:
        """If the kernel state has an unfinished workflow, notify the user.

        Does NOT auto-start the workflow.  A durable workflow recovery record
        takes precedence over the kernel's coarse projection so the user is
        directed to `/workflow resume` instead of accidentally starting a new
        run with the next message.
        """
        if self._workflow_handle is not None and self._workflow_handle.lifecycle in {
            "paused",
            "pausing",
        }:
            return
        recovery_records = self._workflow_recovery_records
        if recovery_records:
            if len(recovery_records) == 1:
                record = next(iter(recovery_records.values()))
                self._ctx.app_state.conversation.notification.set(
                    f"Workflow '{record.workflow_name}' can be resumed at "
                    f"{record.current_phase or 'its saved state'}. "
                    f"Use /workflow resume {record.run_id}."
                )
            else:
                ids = ", ".join(recovery_records)
                self._ctx.app_state.conversation.notification.set(
                    f"{len(recovery_records)} workflows can be resumed. "
                    f"Use /workflow resume for the latest, or /workflow resume <run-id>: {ids}"
                )
            return
        from agenthicc.kernel.state import NodeStatus

        k_state = self._ctx.processor.get_state()
        for wf in k_state.workflows.values():
            if wf.status in (NodeStatus.complete, NodeStatus.failed):
                continue
            if not wf.name:
                continue
            self._ctx.app_state.conversation.notification.set(
                f"Session had an in-progress '{wf.name}' workflow. "
                "No durable resume checkpoint is available; use /workflow reset "
                "or start a new run explicitly."
            )
            return

    def _has_incomplete_workflow(self) -> bool:
        from agenthicc.kernel.state import NodeStatus

        k_state = self._ctx.processor.get_state()
        return any(
            bool(wf.name) and wf.status not in (NodeStatus.complete, NodeStatus.failed)
            for wf in k_state.workflows.values()
        )

    def _maybe_resume_interrupted_turn(self) -> None:
        """PRD-129 Phase 3: re-drive a turn the prior session left incomplete.

        Fires only for a *direct* turn (no in-progress workflow — those are left
        to the workflow's own resume). Re-submits the user message against the
        journal-rehydrated committed projection with a ledger seeded from the
        tools that already ran, so completed side effects are replayed, not
        repeated; it does not roll memory back to the pre-turn count.
        """
        ctx = self._ctx
        plan = ctx.pending_resume
        if (
            plan is None
            or self._has_incomplete_workflow()
            or self._workflow_recovery_records
            or self._workflow_recovery_errors
        ):
            return
        # PRD-182: the journal/memory projection already contains every
        # provider step committed before the interruption. Rolling back to
        # ``base_count`` here would erase that useful context and was the
        # source of the "fresh conversation" symptom after a late failure.
        # Lauren receives the original message with a resume marker and must
        # continue from the retained safe step instead.
        ctx.app_state.conversation.notification.set(
            "↻ Resuming an interrupted turn — completed tools are replayed, not repeated…"
        )
        self._activate_streaming_input()
        self._agent_task = asyncio.create_task(
            self.agent_task_body(str(getattr(plan, "user_message", "")), resume=plan),
            name="resume-turn",
        )

    async def _resume_workflow_task(
        self,
        wf_defn: type[WorkflowPlugin],
        context: object,
        *,
        provider_selection: ResumeProviderProfile,
        provider_runner: object,
        continuation: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        """Resume a WorkflowRunner with the session conversation still attached."""
        from agenthicc.tui.input.unified_session import InputMode
        from agenthicc.workflows.stack_tools import WorkflowHandoff, bind_workflow_tools

        ctx = self._ctx
        selected_config = provider_selection.config
        selected_runner = provider_runner
        handle = self._workflow_handle
        conversation = ctx.session_conversation
        owner_id = turn_id or (
            handle.run_id if handle is not None else f"resume_{uuid.uuid4().hex}"
        )
        acquired = False
        workflow_tools = self._make_workflow_tools()
        handoff_ready = False
        self._input_session.set_mode(InputMode.STREAMING)
        if ctx.approval_svc is not None:
            ctx.approval_svc.reset_turn_memory()
        ctx.app_state.conversation.begin_activity()
        if turn_id is not None:
            self._publish_session_event(
                "turn_started",
                {"tool_surface_generation": ctx.reload.tools.current().generation},
                turn_id=turn_id,
            )
        try:
            import dataclasses as _dc

            startup = ctx.startup
            if startup is not None:
                from agenthicc.runners.startup import ReadinessState

                if (
                    startup.report("provider_journal_restore").state
                    is not ReadinessState.NOT_STARTED
                ):
                    await startup.wait_for("provider_journal_restore")
            if conversation is not None:
                await conversation.acquire(owner_id)
                acquired = True
            if handle is not None:
                # The command marks the handle RESUMING before task creation.
                # Esc can change that to PAUSING while the conversation lock is
                # being acquired; never overwrite that request when control
                # returns to this task.
                if handle.lifecycle == "paused":
                    handle.mark_resuming()
                if handle.checkpoint_supported and handle.lifecycle in {"resuming", "pausing"}:
                    handle.persist_checkpoint(
                        reason="resuming" if handle.lifecycle == "resuming" else "pause_requested"
                    )
                from agenthicc.kernel import Event

                await self._ctx.processor.emit(
                    Event.create(
                        "WorkflowRunResumed",
                        {
                            "run_id": handle.run_id,
                            "workflow_name": handle.workflow_name,
                        },
                    )
                )
            prepare_provider = getattr(selected_runner, "prepare", None)
            if callable(prepare_provider):
                prepare_provider()
            if ctx.session_memory is not None:
                if _preserve_interrupted_memory(ctx.session_memory):
                    ctx.app_state.conversation.append_event(
                        "system",
                        {
                            "text": (
                                "Tool execution history was repaired before workflow resume; "
                                "completed work was preserved."
                            )
                        },
                    )
                continuation_text = (
                    "[WORKFLOW RESUME]\n"
                    f"Workflow: {wf_defn.name}\n"
                    f"Current phase: {(handle.current_phase if handle else None) or 'current'}\n"
                    "The prior agent turn was interrupted safely; preserve completed work "
                    "and continue from the saved phase.\n"
                    f"Original intent: {handle.original_intent if handle else ''}\n"
                    + (f"User continuation: {continuation}" if continuation else "Continue.")
                )
                if handle is not None and continuation:
                    handle.append_continuation(continuation)
                ctx.session_memory.add_user(continuation_text)

            required_phases = tuple(
                phase
                for phase in wf_defn.required_startup_phases
                if isinstance(phase, str) and phase
            )
            if required_phases:
                startup = ctx.startup
                deferred_phases = tuple(phase for phase in required_phases if phase != "provider")
                if deferred_phases:
                    if startup is None:
                        raise RuntimeError(
                            "workflow declares startup dependencies but readiness is unavailable"
                        )
                    for phase in deferred_phases:
                        _prepare_startup_dependency(ctx, phase)
                    await startup.wait_for(*deferred_phases)
            _wf_params = wf_defn.build_params(selected_config.workflows.get(wf_defn.name, {}))
            _phase_specs = wf_defn.phases
            _wf_config = _dc.replace(
                self._wf_config_base,
                agent_runner=cast("AgentRunnerBase", selected_runner),
                cfg=selected_config,
                params=_wf_params,
                workflow_handle=handle,
                phase_subagents=self._install_phase_subagents(),
                session_memory=ctx.session_memory,
                conversation_id=ctx.session_id,
                terminal_wait_policies={
                    phase.name: phase.terminal_wait_policy
                    for phase in _phase_specs
                    if hasattr(phase, "name") and hasattr(phase, "terminal_wait_policy")
                },
                startup=ctx.startup,
                required_startup_phases=required_phases,
            )
            runner = wf_defn.build_runner(_wf_config, ctx.mode_manager)
            # The task argument is normally the same object as the handle's
            # context.  Prefer the handle reference when available so a
            # rehydration or a runner-side context attachment cannot leave a
            # later resume cycle using a stale object.
            resume_context = (
                handle.context if handle is not None and handle.context is not None else context
            )
            from agenthicc.runners.agent_turn_context import (
                bind_background_task_owner,
                bind_turn_notices,
            )

            timeout = selected_config.execution.turn_timeout_s
            async with asyncio.timeout(timeout if timeout and timeout > 0 else None):
                with (
                    bind_background_task_owner(self._tasks, interactive=True),
                    bind_turn_notices(None, self._subscribe_subagent_turn_input),
                ):
                    if handle is not None:
                        from agenthicc.runners.workflow_execution_context import (
                            bind_workflow_execution,
                        )

                        pending_resume = ctx.pending_resume
                        resume_plan = (
                            pending_resume
                            if pending_resume is not None
                            and pending_resume.workflow_run_id == handle.run_id
                            else None
                        )
                        frame = ctx.workflow_stack.top
                        with (
                            bind_workflow_execution(
                                handle.run_id,
                                resume_plan=resume_plan,
                                policy=frame.policy if frame.depth else None,
                                model_request=frame.model_request(),
                            ),
                            bind_workflow_tools(workflow_tools),
                        ):
                            runner_result = await runner.resume(resume_context)
                    else:
                        runner_result = await runner.resume(resume_context)
            if handle is not None and runner_result is not None:
                handle.attach_context(runner_result)
            self._record_returned_workflow_result(runner_result)

            # A custom runner may catch cancellation internally and return
            # while the session has already moved the handle to PAUSING.  A
            # pause request always wins over the normal-return safety net;
            # otherwise the first such interruption would be terminalized and
            # a second ``/workflow resume`` could never reach the saved run.
            if handle is not None and handle.is_pause_requested():
                await self._finalize_workflow_pause(handle)
            else:
                self._finalize_returned_workflow(runner_result)
                await self._finish_workflow_frame(runner_result, wf_defn)
            # PRD-155: completed workflow-bound runs return to Safe.
            _wf_result = ctx.app_state.workflow_run()
            if (
                not ctx.workflow_stack.depth
                and (handle is None or ctx.workflow_stack.top.run_id == handle.run_id)
                and _wf_result is not None
                and getattr(_wf_result, "status", None) == "complete"
                and ctx.app_state.active_mode().default_workflow is not None
            ):
                ctx.mode_manager.set_by_name("Safe")
                ctx.app_state.conversation.notification.set(
                    "✓ Workflow resumed and complete — switched to Safe mode"
                )
        except WorkflowHandoff:
            try:
                self._suspend_workflow_for_child()
            except (OSError, ValueError) as exc:
                self._fail_workflow_run(str(exc), kind="checkpoint_storage")
            else:
                handoff_ready = True
        except asyncio.CancelledError:
            if handle is not None and handle.is_pause_requested():
                await self._finalize_workflow_pause(handle)
            elif handle is not None and handle.lifecycle in {"resuming", "running", "pausing"}:
                self._fail_workflow_run(
                    "cancelled", kind="user_cancelled", announce=not self._handed_off
                )
            ctx.app_state.conversation.close_turn(interrupted=not self._handed_off)
            self._input_session.set_mode(InputMode.IDLE)
        except TimeoutError:
            self._fail_workflow_run("TimeoutError: Workflow turn timed out", kind="timeout")
            self._input_session.set_mode(InputMode.IDLE)
        except Exception as exc:  # noqa: BLE001 - route unexpected workflow failures to the UI
            conv = ctx.app_state.conversation
            error = _fmt_exc(exc)
            error_event_id = getattr(exc, "_agenthicc_error_event_id", None)
            if self._workflow_handle is not None:
                self._fail_workflow_run(
                    error,
                    kind=_workflow_failure_kind(exc),
                    error_event_id=error_event_id,
                )
            elif conv.is_turn_active:
                conv.close_turn(error=error)
            else:
                conv.append_event("error", {"message": error}, event_id=error_event_id)
            self._input_session.set_mode(InputMode.IDLE)
        finally:
            ctx.app_state.conversation.end_activity()
            if acquired and conversation is not None:
                conversation.release(owner_id)
            if turn_id is not None:
                self._publish_session_event(
                    "turn_paused"
                    if handle is not None and handle.lifecycle == "paused"
                    else "turn_failed"
                    if handle is not None and handle.lifecycle == "failed"
                    else "turn_completed",
                    turn_id=turn_id,
                )
            self._agent_task = None
            if handle is not None and handle.lifecycle in {"complete", "failed", "discarded"}:
                self._publish_session_event(
                    "workflow_resume_completed"
                    if handle.lifecycle == "complete"
                    else "workflow_resume_failed"
                    if handle.lifecycle == "failed"
                    else "workflow_discarded",
                    {
                        "run_id": handle.run_id,
                        "workflow": handle.workflow_name,
                        "status": handle.lifecycle,
                        "error": handle.last_error,
                    },
                )
                self._release_workflow_claim(handle)
                self._workflow_handle = None
            pending = workflow_tools.take_pending()
            if pending is not None and not handoff_ready:
                ctx.app_state.conversation.append_event(
                    "system", {"text": "The pending workflow call was dropped when the turn ended."}
                )
                pending = None
            if pending is None or not self._launch_workflow_call(pending):
                self.advance()

    # ── diagnostics (TUX-08 §2.3) ─────────────────────────────────────────────

    def _install_diagnostics_log(self) -> None:
        """Send stray stderr and warnings to the session log, unless ``--debug``.

        Called right after the first frame (which loads no diagnostics code),
        before any post-frame task runs. The first stray write shows one
        transient notice pointing at /logs.
        """
        if self._ctx.app_state.cli_flags.debug:
            return
        from agenthicc.tui.diagnostics import (
            DIAGNOSTICS_NOTICE,
            DiagnosticsLog,
            diagnostics_log_path,
            install_stderr_sink,
        )

        conversation = self._ctx.app_state.conversation
        loop = asyncio.get_running_loop()

        def first_write() -> None:
            # A library may write from any thread; the notice is set on the loop.
            loop.call_soon_threadsafe(conversation.notify, "info", DIAGNOSTICS_NOTICE)

        sink = DiagnosticsLog(diagnostics_log_path(self._ctx.session_id), first_write)
        install_stderr_sink(sink)
        # A text stream with a real file descriptor, so a child given
        # sys.stderr writes into the log too.
        self._workspace.redirect_stderr(cast("TextIO", sink))

    # ── main loop ─────────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Start tasks, run input session, tear down."""
        from agenthicc.tui.runtime import (
            BackgroundWorkCommand,
            CycleAgentCommand,
            InterruptAgentCommand,
            OpenAgentsHubCommand,
            OpenPaletteCommand,
            OpenShortcutsCommand,
            OpenSubagentsCommand,
            OpenTranscriptCommand,
            ScrollPaneCommand,
            SendMessageCommand,
        )

        ctx = self._ctx

        ctx.command_bus.register(SendMessageCommand, self.handle_send)
        ctx.command_bus.register(OpenTranscriptCommand, self._open_transcript_command)
        ctx.command_bus.register(ScrollPaneCommand, self._scroll_pane_command)
        ctx.command_bus.register(CycleAgentCommand, self._cycle_agent_command)
        ctx.command_bus.register(InterruptAgentCommand, self.handle_interrupt)
        ctx.command_bus.register(OpenAgentsHubCommand, self._open_agents_hub_command)
        ctx.command_bus.register(OpenSubagentsCommand, self._open_subagents_command)
        ctx.command_bus.register(BackgroundWorkCommand, self._background_work_command)
        ctx.command_bus.register(OpenPaletteCommand, self._open_palette_command)
        ctx.command_bus.register(OpenShortcutsCommand, self._open_shortcuts_command)

        startup = ctx.startup
        if startup is not None:
            startup.begin("first_frame")
        try:
            self._workspace.start()
        except Exception as exc:
            if startup is not None:
                from agenthicc.runners.startup import ReadinessState

                startup.finish(
                    "first_frame",
                    ReadinessState.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise
        if startup is not None:
            startup.finish("first_frame")
            startup.record_first_frame_modules(len(sys.modules))
        self._install_diagnostics_log()
        self._start_terminal_feedback()
        self._wire_approval_overlay()
        # AGX-13: the user's key bindings, hot-reloaded while the session runs.
        # They load right after the first frame (whose hints use the defaults)
        # and before any key is read, which keeps the module off startup.
        from agenthicc.tui.keymap_service import KeymapService

        self._keymap_service = KeymapService(ctx.app_state)
        # TUIR-04: measure loop lag and name stalls for /perf (after the first
        # frame, so the monitor costs startup nothing).
        from agenthicc.tui.loop_lag import LoopLagMonitor

        self._loop_lag = LoopLagMonitor()
        self._loop_lag.start()
        # The Live shell is now visible. Discovery may execute trusted or
        # project extension code, so it starts only after that first frame and
        # is joined at the agent-operation boundary.
        self._start_deferred_startup()
        self._tasks.start(self._watch_agent_definitions(), name="agent-definitions-watch")
        self._start_agent_runtime()
        await self._show_welcome()
        if ctx.resumed:
            from agenthicc.runners.startup import ReadinessState
            from agenthicc.tui.runtime.session_log import (
                load_recent_transcript_page,
                user_message_history_from_events,
            )

            behaviour = ctx.cfg.behaviour
            replay_turns = behaviour.resume_transcript_turns
            max_events = behaviour.resume_transcript_max_events
            max_bytes = behaviour.resume_transcript_max_bytes
            max_event_bytes = behaviour.resume_transcript_max_event_bytes
            if startup is not None:
                startup.begin("transcript_preview_read")
            try:
                preview = await asyncio.to_thread(
                    load_recent_transcript_page,
                    ctx.session_id,
                    last_turns=replay_turns,
                    max_events=max_events,
                    max_bytes=max_bytes,
                    max_event_bytes=max_event_bytes,
                )
            except asyncio.CancelledError:
                if startup is not None:
                    startup.finish(
                        "transcript_preview_read",
                        ReadinessState.CANCELLED,
                        error="cancelled",
                    )
                raise
            except Exception as exc:  # noqa: BLE001 - transcript is presentation-only
                preview = None
                if startup is not None:
                    startup.finish(
                        "transcript_preview_read",
                        ReadinessState.DEGRADED,
                        error=f"{type(exc).__name__}: {exc}",
                    )
            else:
                if startup is not None:
                    startup.finish("transcript_preview_read")

            page_events = preview.events if preview is not None else []
            if startup is not None:
                startup.begin("input_history_projection")
            self._input_session.set_history(user_message_history_from_events(page_events))
            if startup is not None:
                startup.finish("input_history_projection")

            if startup is not None:
                startup.begin("transcript_preview_render")
            try:
                await self._workspace.replay_transcript(page_events)
            except asyncio.CancelledError:
                if startup is not None:
                    startup.finish(
                        "transcript_preview_render",
                        ReadinessState.CANCELLED,
                        error="cancelled",
                    )
                raise
            except Exception as exc:  # noqa: BLE001 - input must remain usable
                if startup is not None:
                    startup.finish(
                        "transcript_preview_render",
                        ReadinessState.DEGRADED,
                        error=f"{type(exc).__name__}: {exc}",
                    )
            else:
                if startup is not None:
                    startup.finish("transcript_preview_render")
            if preview is not None and preview.notice:
                ctx.app_state.conversation.notify_transient(preview.notice, duration=8.0)
        # ``/rewind`` leaves the prompt it forked at for the new session's composer.
        from agenthicc.tui.transcript.fork import take_session_draft

        draft = take_session_draft(ctx.session_id)
        if draft:
            self._input_session.set_text(draft)
        proc_task = asyncio.create_task(ctx.processor.run())
        loop_manager = vars(self).get("_loop_manager")
        if loop_manager is not None:
            await loop_manager.start(rehydrate=bool(ctx.resumed))
        self._start_account_check()

        async def _tick() -> None:
            question_second: int | None = None
            while True:
                # 10 Hz: spinner frames and the elapsed-time clock (AGX-11).
                await asyncio.sleep(0.1)
                # Approval and question requests suspend the LLM turn while
                # the overlay owns the terminal. Freeze animation during that
                # wait so SIGWINCH redraws do not race a changing status bar.
                pending = ctx.app_state.pending_approval()
                ctx.app_state.conversation.tick(paused=pending is not None)
                if self._presence is not None:
                    self._presence.update()
                if _optional_field(pending, "kind") == "questions":
                    deadline = _optional_field(pending, "deadline_at")
                    if isinstance(deadline, (int, float)):
                        import time as _time

                        remaining = max(0, int(deadline - _time.time() + 0.999))
                        if remaining != question_second:
                            question_second = remaining
                            self._workspace._redraw()
                else:
                    question_second = None

        tick_task = asyncio.create_task(_tick())
        keymap_service = vars(self).get("_keymap_service")
        keymap_task = asyncio.create_task(
            keymap_service.watch() if keymap_service is not None else asyncio.sleep(0)
        )
        try:
            self._start_attention_routing()
            if self._hosted_view is None:
                await self._input_session.run()
            else:
                await self._hosted_view.run(self)
        finally:
            # Input can exit while an ESC-triggered cancellation is still
            # unwinding. Cancel and await the owned task before closing the
            # session; otherwise Windows may leave its executor/terminal wait
            # alive during asyncio shutdown.
            self._msg_queue.clear()
            self._stop_subagent_wakes()
            await self._tasks.aclose()
            monitor = vars(self).get("_loop_lag")
            if monitor is not None:
                await monitor.stop()
            if loop_manager is not None:
                await loop_manager.shutdown()
            agent_task = self._agent_task
            if agent_task is not None and not agent_task.done():
                agent_task.cancel()
            tick_task.cancel()
            keymap_task.cancel()
            proc_task.cancel()
            owned: list[asyncio.Task[object] | asyncio.Task[None]] = [
                task
                for task in (self._runtime_task, self._account_task, self._ad_task)
                if task is not None
            ]
            for task in owned:
                task.cancel()
            startup = ctx.startup
            if startup is not None:
                await startup.close()
            await asyncio.gather(
                *([agent_task] if agent_task else []),
                tick_task,
                keymap_task,
                proc_task,
                *owned,
                return_exceptions=True,
            )
            self._stop_terminal_feedback()
            try:
                self._workspace.stop()
            finally:
                # After the live region has given sys.stderr back.
                from agenthicc.tui.diagnostics import uninstall_stderr_sink

                uninstall_stderr_sink()
            # The fullscreen layout could not show the hint; the normal screen can.
            resume_hint = self._input_session.deferred_exit_hint
            if resume_hint:
                from agenthicc.tui.input.renderer import show_exit_hint

                show_exit_hint(resume_hint)
            agents_service, self._agents_service = self._agents_service, None
            if agents_service is not None:
                await agents_service.close()
            attention_lease, self._attention_lease = self._attention_lease, None
            if attention_lease is not None:
                attention_lease.close()


# ── thin factory (≤60 lines) ──────────────────────────────────────────────────


def _resolved_directory(path: str) -> Path:
    """Expand ``~`` and resolve *path* (touches the filesystem)."""
    return Path(path).expanduser().resolve()


async def _run_tui_session(
    resume_id: str | None = None,
    cli_overrides: list[str] | None = None,
    record_cassette: str | None = None,
    cli_flags: CLIFlags | None = None,
    config_path: str | None = None,
    cli_secret_overrides: list[str] | None = None,
    cwd: str | None = None,
    mode_name: str | None = None,
    workflow_name: str | None = None,
    agent_name: str | None = None,
    owner_lease: SessionOwnerLease | None = None,
    config: AgenthiccConfig | None = None,
    continue_session: bool = False,
    effort: str | None = None,
) -> None:
    """Run the reactive TUI, optionally from a resumed session's project.

    A session can hand over to another (AGX-05 §5.2): switching to an agent
    from the agents hub runs that agent's session, and the original one
    reopens when it ends. After ``/background`` the agents hub opens with the
    new background agent selected.
    """

    async def run_once(
        directory: str | None,
        *,
        session_id: str | None,
        first: bool = False,
        reload_config: bool = False,
    ) -> SessionSwitch | None:
        return await _run_tui_session_in(
            directory,
            resume_id=session_id,
            cli_overrides=cli_overrides,
            record_cassette=record_cassette,
            cli_flags=cli_flags,
            config_path=config_path,
            cli_secret_overrides=cli_secret_overrides,
            mode_name=mode_name if first else None,
            workflow_name=workflow_name if first else None,
            agent_name=agent_name if first else None,
            # ``--effort`` lasts for the process, so every session it hands over to has it.
            effort=effort,
            owner_lease=owner_lease if first else None,
            continue_session=continue_session and first,
            # A new project directory has its own project configuration.
            config=None if reload_config else config,
        )

    async def run_target(action: str, target: str) -> SessionSwitch | None:
        directory = await _switch_target_directory(
            action, target, config_path=config_path, overrides=tuple(cli_overrides or ())
        )
        if directory is None:
            return None
        return await run_once(directory, session_id=target)

    switch = await run_once(cwd, session_id=resume_id, first=True)
    returns: list[tuple[str, str]] = []
    while True:
        if switch is None:
            if not returns:
                return
            origin, origin_cwd = returns.pop()
            switch = await run_once(origin_cwd, session_id=origin)
        elif switch.action == "directory":
            switch = await run_once(switch.target, session_id=None, reload_config=True)
        elif switch.action == "fork":
            switch = await run_once(switch.origin_cwd, session_id=switch.target)
        elif switch.action == "hub":
            result = await _agents_hub_after_background(
                switch.target,
                config_path=config_path,
                overrides=tuple(cli_overrides or ()),
                secret_overrides=tuple(cli_secret_overrides or ()),
                config=config,
                effort=effort or "",
            )
            switch = None
            if (
                result is not None
                and result.session_id is not None
                and result.action in ("attach", "open_saved")
            ):
                switch = await run_target(result.action, result.session_id)
        else:
            returns.append((switch.origin, switch.origin_cwd))
            target = switch.target
            try:
                switch = await run_target(switch.action, target)
            except Exception as exc:  # noqa: BLE001 - the origin session must come back
                # The hub promised "This session reopens when you leave it". A target that
                # cannot open (a hosted runtime that did not start, say) used to end the whole
                # process with a traceback instead.
                reason = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                print(f"Unable to open session {target}: {reason}", file=sys.stderr)
                switch = None


async def _switch_target_directory(
    action: str, target: str, *, config_path: str | None, overrides: tuple[str, ...]
) -> str | None:
    """Prepare the session to switch to; return its project directory.

    A background agent is first stopped and released to the foreground
    (``attach_foreground``); a saved session opens in the directory it
    recorded.
    """
    if action == "open_saved":
        from agenthicc.sessions import _load_all_session_indexes

        record = _load_all_session_indexes().get(target, {})
        directory = record.get("cwd")
        if isinstance(directory, str) and await asyncio.to_thread(os.path.isdir, directory):
            return directory
        return os.getcwd()
    from agenthicc.background import (
        BackgroundStore,
        BackgroundSupervisor,
        load_background_settings,
    )

    settings = load_background_settings(config_path=config_path, overrides=overrides)
    store = BackgroundStore(settings.store_root)
    supervisor = BackgroundSupervisor.from_settings(store, settings)
    try:
        foreground = await asyncio.to_thread(supervisor.attach_foreground, target)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        print(f"Unable to attach background agent {target}: {exc}", file=sys.stderr)
        return None
    return foreground.cwd


async def _agents_hub_after_background(
    session_id: str,
    *,
    config_path: str | None,
    overrides: tuple[str, ...],
    secret_overrides: tuple[str, ...],
    config: AgenthiccConfig | None,
    effort: str = "",
) -> HubResult | None:
    """After ``/background``: the agents hub with the new background agent selected."""
    from rich.console import Console

    from agenthicc.background import (
        BackgroundStore,
        BackgroundSupervisor,
        background_enabled,
        load_background_settings,
    )
    from agenthicc.tui.terminal.backend import get_backend
    from agenthicc.tui.workspace.agents_hub import DispatchDefaults, run_agents_hub
    from agenthicc.tui.workspace.agents_hub.sources import HubSources

    if not get_backend().is_interactive():
        return None
    settings = load_background_settings(config_path=config_path, overrides=overrides)
    if not background_enabled(settings):
        return None
    store = BackgroundStore(settings.store_root)
    return await run_agents_hub(
        Console(highlight=False),
        store=store,
        supervisor=BackgroundSupervisor.from_settings(store, settings),
        settings=settings.manager,
        sources=HubSources.default(Path.cwd()),
        select=session_id,
        dispatch=DispatchDefaults(
            config_path=config_path,
            set_overrides=overrides,
            set_secret_overrides=secret_overrides,
            effort=effort,
        ),
        ui=config.ui if config is not None else None,
    )


async def _run_tui_session_in(
    cwd: str | None,
    *,
    resume_id: str | None,
    cli_overrides: list[str] | None,
    record_cassette: str | None,
    cli_flags: CLIFlags | None,
    config_path: str | None,
    cli_secret_overrides: list[str] | None,
    mode_name: str | None,
    workflow_name: str | None,
    agent_name: str | None,
    owner_lease: SessionOwnerLease | None,
    config: AgenthiccConfig | None,
    continue_session: bool = False,
    effort: str | None = None,
) -> SessionSwitch | None:
    """Run one session, in *cwd* when given; return where to go next."""
    from agenthicc.background.settings import background_enabled, load_background_settings
    from agenthicc.tui.terminal.backend import get_backend

    previous_cwd = os.getcwd()
    if cwd is not None:
        os.chdir(await asyncio.to_thread(_resolved_directory, cwd))
    try:
        if owner_lease is None and get_backend().is_interactive():
            from agenthicc.runners.process_lease import process_identity

            identity = process_identity(os.getpid())
            settings = load_background_settings(
                config_path=config_path, overrides=tuple(cli_overrides or ())
            )
            if background_enabled(settings) and identity is not None and identity[1]:
                from agenthicc.background.model import SessionStatus
                from agenthicc.background.store import BackgroundStore, SessionNotFound
                from agenthicc.cli.context import CLIContext, CLIFlags
                from agenthicc.runners.hosted_session import (
                    attach_hosted_terminal,
                    run_hosted_terminal,
                )
                from agenthicc.runners.hosted_transport import LocalControllerUnavailable

                if resume_id is not None:
                    store = BackgroundStore(settings.store_root)
                    try:
                        existing = await asyncio.to_thread(store.get, resume_id)
                    except SessionNotFound:
                        existing = None
                    if (
                        existing is not None
                        and existing.live_handoff is not None
                        and existing.status
                        in {
                            SessionStatus.ATTACHED,
                            SessionStatus.RUNNING,
                            SessionStatus.WAITING_APPROVAL,
                            SessionStatus.WAITING_INPUT,
                        }
                    ):
                        return await attach_hosted_terminal(existing)
                try:
                    return await run_hosted_terminal(
                        CLIContext(
                            resume_id=resume_id,
                            continue_session=continue_session,
                            config_path=config_path,
                            set_overrides=tuple(cli_overrides or ()),
                            set_secret_overrides=tuple(cli_secret_overrides or ()),
                            flags=cli_flags or CLIFlags(),
                            record_cassette=record_cassette,
                            mode_name=mode_name,
                            workflow_name=workflow_name,
                            agent_name=agent_name,
                            effort=effort,
                        )
                    )
                except LocalControllerUnavailable as exc:
                    print(f"{exc}. Starting a terminal-owned session.", file=sys.stderr)
        if continue_session and resume_id is None:
            selected = _select_and_claim_latest_session()
            if selected is not None:
                resume_id, owner_lease = selected
        return await _run_tui_session_impl(
            resume_id=resume_id,
            cli_overrides=cli_overrides,
            record_cassette=record_cassette,
            cli_flags=cli_flags,
            config_path=config_path,
            cli_secret_overrides=cli_secret_overrides,
            mode_name=mode_name,
            workflow_name=workflow_name,
            agent_name=agent_name,
            effort=effort,
            owner_lease=owner_lease,
            config=config,
        )
    finally:
        if cwd is not None:
            os.chdir(previous_cwd)


async def _run_tui_session_impl(
    resume_id: str | None = None,
    cli_overrides: list[str] | None = None,
    record_cassette: str | None = None,
    cli_flags: CLIFlags | None = None,
    config_path: str | None = None,
    cli_secret_overrides: list[str] | None = None,
    mode_name: str | None = None,
    workflow_name: str | None = None,
    agent_name: str | None = None,
    owner_lease: SessionOwnerLease | None = None,
    config: AgenthiccConfig | None = None,
    hosted_view: HostedView | None = None,
    effort: str | None = None,
) -> SessionSwitch | None:
    """Reactive TUI session — single entry point, no legacy branches.

    Returns where to go when the session ends (:class:`SessionSwitch`).
    """
    from agenthicc.tui.input.unified_session import TerminalHooks, UnifiedInputSession
    from agenthicc.tui.workspace import Workspace

    cassette_base: Path | None = Path(record_cassette) if record_cassette else None

    ctx = None
    try:
        ctx = await _build_session_context(
            resume_id,
            cli_overrides,
            cassette_base,
            config_path=config_path,
            cli_secret_overrides=cli_secret_overrides,
            mode_name=mode_name,
            workflow_name=workflow_name,
            agent_name=agent_name,
            effort=effort,
            owner_lease=owner_lease,
            config=config,
        )
        assert ctx.startup is not None
        ctx.startup.begin("tui_shell")
        # PRD-79: stamp CLIFlags onto AppState immediately after creation; frozen for session lifetime.
        if cli_flags is not None:
            ctx.app_state.cli_flags = cli_flags
        session_startup = ctx.startup
        assert session_startup is not None
        if hosted_view is not None:
            ctx.console.width, ctx.console.height = hosted_view.columns, hosted_view.rows
        workspace = Workspace(
            ctx.app_state,
            ctx.console,
            max_live_tool_calls=ctx.cfg.tools.max_live_tool_calls,
            group_exploratory_calls=ctx.cfg.tools.group_exploratory_calls,
            startup=session_startup,
            composer_max_rows=ctx.cfg.behaviour.composer_max_rows,
            frame_interval_s=ctx.cfg.behaviour.frame_interval_ms / 1_000.0,
        )

        def _input_ready(interactive: bool) -> None:
            from agenthicc.runners.startup import ReadinessState

            report = session_startup.report("time_to_interactive_input")
            if report.state.value == "loading":
                session_startup.finish(
                    "time_to_interactive_input",
                    ReadinessState.READY if interactive else ReadinessState.DEGRADED,
                    error=None if interactive else "non-interactive terminal",
                )

        input_session = UnifiedInputSession(
            app_state=ctx.app_state,
            command_bus=ctx.command_bus,
            trigger_registry=ctx.trigger_registry,
            mode_manager=ctx.mode_manager,
            overlay_host=workspace.overlays,
            cwd=Path(os.getcwd()),
            cfg=ctx.cfg,
            history=[] if ctx.resumed else None,
            on_ready=_input_ready,
            terminal_hooks=TerminalHooks(
                # TUX-04 §2.4: the editor gets the screen while it runs.
                suspend=workspace.suspend_for_external_process,
                resume=workspace.resume_after_external_process,
                repaint=workspace.repaint,
                runtime_dir=_SESSIONS_DIR / str(ctx.session_id),
                handoff=hosted_view.run_terminal_operation if hosted_view is not None else None,
                edit_prompt=hosted_view.edit_prompt if hosted_view is not None else None,
            ),
        )
        session = TUISession(ctx, workspace, input_session)
        session._hosted_view = hosted_view
        ctx.startup.finish("tui_shell")
        from agenthicc.background.terminals import (
            set_current_terminal_manager,
        )

        terminal_context_token = set_current_terminal_manager(ctx.terminal_manager)
    except BaseException:
        # Workspace/input construction can fail after the durable context has
        # opened journals, providers, MCP/browser resources, or projection
        # tasks.  Run the same idempotent close boundary used by a live TUI so
        # partial startup cannot strand the session owner or its handles.
        try:
            if ctx is not None:
                await _close_tui_session_resources(ctx, None, None, None)
        except BaseException as close_exc:  # noqa: BLE001 - preserve the startup failure
            if ctx is not None:
                record_advisory_failure(
                    "tui_session.close_after_failed_startup",
                    close_exc,
                    session_id=ctx.session_id,
                )
        raise
    try:
        await session.run()
    finally:
        await _close_tui_session_resources(
            ctx, session, terminal_context_token, cassette_base, release_owner=hosted_view is None
        )
    return session.switch


async def _close_tui_session_resources(
    ctx: SessionContext,
    session: TUISession | None,
    terminal_context_token: contextvars.Token[TerminalManager | None] | None,
    cassette_base: Path | None,
    *,
    release_owner: bool = True,
) -> None:
    """Close TUI resources and release the outer session lease last."""

    try:
        from agenthicc.background.terminals import reset_current_terminal_manager

        if terminal_context_token is not None:
            reset_current_terminal_manager(terminal_context_token)
        # A clean TUI exit releases the workflow claim while leaving a running
        # or paused checkpoint available for the next --resume invocation.
        if session is not None:
            session._release_workflow_claim(session._workflow_handle)
            session._terminal_unsub()
            session._workflow_mode_unsub()
        await ctx.reload.close()
        ctx.session_log.close()
        # PRD-129 Phase 2: close the durable conversation journal handle.
        _close = getattr(ctx.session_memory, "close", None)
        if callable(_close):
            _close()
        # PRD-132 L1: close + clear the workspace file cache.
        from agenthicc.tools.fs.file_cache import (
            configure_file_cache,
            get_file_cache,
        )

        _fc = get_file_cache()
        if _fc is not None:
            _fc.close()
            configure_file_cache(None)
        startup = ctx.startup
        if startup is not None:
            await startup.close()
        if ctx.mcp_registry:
            await ctx.mcp_registry.shutdown()
        if ctx.semantic_index is not None:
            await ctx.semantic_index.aclose()
        browser_manager = ctx.browser_manager
        if browser_manager is not None:
            await browser_manager.close_session()
        await ctx.terminal_manager.close()
        if ctx.kernel_projection_task is not None:
            ctx.kernel_projection_task.cancel()
            await asyncio.gather(ctx.kernel_projection_task, return_exceptions=True)
        session_service = ctx.session_service
        if session_service is not None:
            await session_service.close()
        if cassette_base is not None:
            _write_cassette_meta(cassette_base / ctx.session_id, ctx.session_id)
    finally:
        owner_lease = ctx.owner_lease
        if owner_lease is not None and release_owner:
            owner_lease.release()


def _write_cassette_meta(cassette_dir: Path, session_id: str) -> None:
    """Write meta.json alongside the cassette files."""
    import json as _json
    from datetime import datetime

    meta = {
        "session_id": session_id,
        "recorded_at": datetime.now(UTC).isoformat(),
        "intent": "",  # filled in manually or from history
    }
    try:
        (cassette_dir / "meta.json").write_text(_json.dumps(meta, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _select_and_claim_latest_session() -> tuple[str, SessionOwnerLease] | None:
    """Resolve `--continue` and claim the selected session before async startup."""

    coordinator = SessionOpenCoordinator(_SESSIONS_DIR)
    if _find_latest_session_for_cwd is not find_latest_session_for_cwd:
        # Preserve the module-level test seam while keeping production on the
        # atomic coordinator path.  A patched resolver is also useful for
        # embedders that supply their own session index.
        selected = _find_latest_session_for_cwd()
        if selected is None:
            return None
        return selected, coordinator.acquire_existing(selected, entrypoint="tui")
    return coordinator.select_latest_for_cwd(os.getcwd(), entrypoint="tui")


def _exit_for_session_owner_conflict(exc: SessionAlreadyActiveError) -> NoReturn:
    """Render the safe, actionable TUI conflict and terminate the invocation."""

    print(format_session_conflict(exc), file=sys.stderr)
    raise SystemExit(exc.exit_code)


# ── sync entry point (unchanged) ─────────────────────────────────────────────


def _run_tui(ctx: CLIContext) -> None:
    from importlib.util import find_spec

    if find_spec("rich") is None:
        print("error: TUI requires rich — pip install agenthicc", file=sys.stderr)
        sys.exit(1)

    # Crash-safe terminal restore (PRD-107, Layer 5).
    # Cover all exit paths: normal exit (finally below), atexit, SIGTERM, SIGHUP.
    import atexit
    import signal as _signal

    atexit.register(_reset_terminal_on_exit)

    def _sig_exit(signum: int, frame: object) -> None:
        _reset_terminal_on_exit()
        sys.exit(0)

    try:
        _signal.signal(_signal.SIGTERM, _sig_exit)
        _signal.signal(_signal.SIGHUP, _sig_exit)
    except (AttributeError, OSError):
        pass  # Windows / non-TTY environments

    resume_id: str | None = ctx.resume_id
    owner_lease: SessionOwnerLease | None = None
    hosted_continue = False
    if resume_id is None and ctx.continue_session:
        from agenthicc.background.settings import background_enabled, load_background_settings
        from agenthicc.runners.process_lease import process_identity
        from agenthicc.tui.terminal.backend import get_backend

        if get_backend().is_interactive():
            settings = load_background_settings(
                config_path=ctx.config_path, overrides=ctx.set_overrides
            )
            hosted_continue = (
                background_enabled(settings) and process_identity(os.getpid()) is not None
            )
    if resume_id is None and ctx.continue_session and not hosted_continue:
        try:
            selected = _select_and_claim_latest_session()
        except SessionAlreadyActiveError as exc:
            _exit_for_session_owner_conflict(exc)
        except SessionStorageError as exc:
            print(f"error: {exc.code}: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        if selected is not None:
            resume_id, owner_lease = selected
        if resume_id is None:
            print("No previous session found for this directory. Starting fresh.")

    try:
        asyncio.run(
            _run_tui_session(
                resume_id=resume_id,
                cli_overrides=list(ctx.set_overrides),
                record_cassette=ctx.record_cassette,
                cli_flags=ctx.flags,
                config_path=ctx.config_path,
                cli_secret_overrides=list(ctx.set_secret_overrides),
                mode_name=ctx.mode_name,
                workflow_name=ctx.workflow_name,
                agent_name=ctx.agent_name,
                effort=ctx.effort,
                owner_lease=owner_lease,
                config=ctx.config,
                continue_session=hosted_continue,
            )
        )
    except SessionAlreadyActiveError as exc:
        _exit_for_session_owner_conflict(exc)
    except SessionStorageError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - render unexpected startup errors for the operator
        print(f"TUI error: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        # Windows can still deliver a console Ctrl+C as an OS-level interrupt
        # when a host terminal ignores the raw-input mode request. Treat it as
        # a normal TUI exit after asyncio has run its cleanup path; never leave
        # a traceback or a half-reset terminal behind.
        pass
    finally:
        if owner_lease is not None:
            owner_lease.release()
        _reset_terminal_on_exit()
