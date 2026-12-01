"""Build the session-bound ``spawn_subagents`` tool (PRD-124).

The tool is deliberately a factory rather than a process-global callable. A
parent turn supplies the factory with the effective model, already-filtered
visible tools, ConversationStore, retry/usage services, approval policy, and
the session's durable conversation journal. The resulting callable validates a
list of typed task requests, checks the complete-pool resume cache, runs a
:class:`~agenthicc.subagents.pool.SubagentPool` when necessary, and returns a
labelled aggregate suitable for a provider tool result. The aggregate retains
complete worker output; only scroll/kernel presentation fields are bounded.

The provider schema is part of this module's contract.  ``context`` is an
optional task field, but it is included in the generated decorated metadata
because it becomes part of the worker prompt and resume fingerprint.  Keep
the schema repair in :func:`_augment_type_schema` when changing the input
shape; it accommodates the lauren-ai TypedDict schema walker used by the
supported runtime.

NOTE: intentionally no ``from __future__ import annotations`` — @tool()
inspects type annotations at decoration time using ``get_type_hints()``.
Postponed evaluation (PEP 563) breaks that inspection.
"""

import asyncio
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, TypedDict, cast

from agenthicc.config import SubagentSettings
from agenthicc.effort import EFFORTS as _EFFORTS
from agenthicc.result_contracts import project_result_value, validate_result_value
from agenthicc.skills.tools import current_skill_use
from agenthicc.subagents.communication import (
    PoolHandle,
    journal_parent_updates,
    make_parent_communication_tools,
    registry_for_session,
)
from agenthicc.subagents.dependencies import validate_dependencies
from agenthicc.subagents.directory import PoolDirectory
from agenthicc.subagents.spawn_mode import SpawnMode, background_receipt_text, current_spawn_mode
from agenthicc.subagents.policy import SubagentExecutionPolicy
from agenthicc.subagents.providers import ProviderRefusal, ProviderRoute
from agenthicc.tools.surface import ToolSurface
from agenthicc.subagents.pool import (
    SubagentTask,
    _is_mutating_tool,
    _redact_result_value,
    tool_tags,
    type_surface,
    unusable_reason,
)
from agenthicc.subagents.types import FORK_TYPE, SubagentTypeRegistry, SubagentTypeSpec
from agenthicc.subagents.workflow_task import (
    WorkflowTaskAdmission,
    WorkflowTaskRefusal,
    WorkflowTaskSelection,
    workflow_task_admission,
)
from agenthicc.tools.base import tool_name

if TYPE_CHECKING:
    from lauren_ai._agents._runner import AgentRunnerBase
    from lauren_ai._tools import ToolMeta
    from agenthicc.config import ExecutionSettings
    from agenthicc.kernel.processor import EventProcessor
    from agenthicc.memory.journal import ConversationJournal
    from agenthicc.plugins.registry import ToolRegistry
    from agenthicc.subagents.fork import ForkBase, ForkSource
    from agenthicc.subagents.providers import ProviderRouter
    from agenthicc.tools.base import ToolLike
    from agenthicc.runners.retry import RetryConfig
    from agenthicc.runners.usage_ledger import UsageLedger
    from agenthicc.tools.approval import ApprovalBroker
    from agenthicc.tools.workspace_access import WorkspaceAccessPolicy
    from agenthicc.tui.conversation_store import AppState, ConversationStore

__all__ = ["make_spawn_subagents_tool"]

#: Shown to the parent model in the tool description (SUBAGENT-15): how to use a
#: pool to hasten work without two workers overwriting each other.
_PARALLEL_GUIDANCE = (
    "Delegate independent work in parallel. Workers cannot see this conversation: put file "
    "paths, interfaces and acceptance checks in `task` / `context`. A task with `fork: true` "
    "does see it: it starts from the conversation so far, with your tools and instructions, "
    "and reads all of that history as input (cheaper only where the provider caches it), so "
    "use it when the task needs what the conversation already holds, not for self-contained "
    "work. Give each worker different "
    "files. When more than one can change files, each runs in its own git worktree and its "
    "changes are applied to your workspace as it finishes; overlapping edits are reported as "
    "conflicts."
)

_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")


def _model_allowed(model: str, provider: str, allowed_models: frozenset[str] | None) -> bool:
    """Check a model ID against the operator's optionally provider-qualified allow-list."""
    if allowed_models is None:
        return True
    return model in allowed_models or f"{provider}/{model}" in allowed_models


def _checked_model(
    raw: str, provider: str, allowed_models: frozenset[str] | None
) -> tuple[str | None, str]:
    """Validate a model named by the call or by one task: ``(model, "")`` or ``(None, error)``.

    The model must be an identifier on the session provider (a provider
    qualifier, when present, must name that provider) and must pass the
    operator's ``subagents.allowed_models``.
    """
    model = raw.strip()
    if not model or not _MODEL_ID.fullmatch(model):
        return None, "model must be a model identifier"
    from agenthicc.config import SUPPORTED_PROVIDERS

    model_provider, separator, model_id = model.partition("/")
    if separator and model_provider.casefold() in SUPPORTED_PROVIDERS:
        if model_provider.casefold() != provider.casefold():
            return None, (
                f"model provider {model_provider!r} does not match session provider {provider!r}"
            )
        model = model_id
    if not _model_allowed(model, provider, allowed_models):
        return None, (
            f"model {model!r} is not in subagents.allowed_models: "
            f"{', '.join(sorted(allowed_models or ()))}"
        )
    return model, ""


async def _provider_ceiling(
    profiles: list[str],
    policy: SubagentExecutionPolicy | None,
    approvals: "ApprovalBroker | None",
) -> dict[str, object] | None:
    """Apply the Safe/Plan/Yolo ceiling to sending work to another provider, or ``None`` to go on.

    Sending a task and its context to a provider is outbound network use, so the
    session's mode decides: Plan blocks it, Safe asks the person once for the
    profiles named, Yolo allows it. With no approval channel an ask is a refusal.
    A call with no mode policy (no capability hooks at all) has no ceiling.
    """
    if policy is None:
        return None
    network = "network"
    if network in policy.blocked_capabilities:
        return {
            "ok": False,
            "status": "refused",
            "error_code": "provider_blocked_by_mode",
            "error": (
                f"{policy.mode_name} mode blocks sending work to another provider "
                f"({', '.join(profiles)})"
            ),
        }
    if network not in policy.approval_required:
        return None
    declined: dict[str, object] = {
        "ok": False,
        "status": "refused",
        "error_code": "provider_not_approved",
        "error": (
            f"{policy.mode_name} mode asks before sending work to another provider "
            f"({', '.join(profiles)}) and it was not approved"
        ),
    }
    if approvals is None:
        return declined
    from agenthicc.tools.approval import ApprovalRequest

    response = await approvals.request_approval(
        ApprovalRequest(
            tool_name="spawn_subagents",
            tool_use_id="",
            tool_input={"provider_profiles": list(profiles)},
            capabilities=frozenset({network}),
            event=asyncio.Event(),
            reason=(
                f"{policy.mode_name} mode asks before sending worker tasks to another provider "
                f"({', '.join(profiles)})."
            ),
        )
    )
    return None if response.allowed else declined


def _checked_effort(raw: str) -> tuple[str | None, str]:
    """Validate an effort named by the call or by one task: ``(effort, "")`` or ``(None, error)``."""
    effort = raw.strip().casefold()
    if effort not in _EFFORTS:
        return None, f"effort must be one of {', '.join(_EFFORTS)}"
    return effort, ""


class _SpawnTaskInput(TypedDict):
    """Structured task input accepted by ``spawn_subagents``.

    Lauren-ai builds the provider JSON schema from this TypedDict.  Keeping
    ``context`` in the schema is important: the runtime has always accepted
    it, and it is part of the worker's prompt, so omitting it made the
    model-facing contract disagree with the actual validator.
    """

    #: Required unless ``fork`` is true; a fork has no role (SUBAGENT-33).
    type: str | None
    task: str
    #: SUBAGENT-33: start this worker from the conversation so far, with the parent's tools.
    fork: bool | None
    # ``str | None`` is intentional rather than ``NotRequired[str]``.  The
    # lauren-ai schema generator treats Optional annotations as non-required,
    # while its current TypedDict walker does not yet understand PEP 655's
    # ``NotRequired`` marker.
    context: str | None
    workflow: str | None
    params: dict[str, str] | None
    #: SUBAGENT-28: this task's own model and effort. Both need the operator's
    #: ``subagents.allow_call_overrides`` and follow the rules of the call-wide
    #: ``model`` and ``effort``, which they override for this task only.
    model: str | None
    effort: str | None
    #: SUBAGENT-29: a name other tasks of this call can depend on, and the names
    #: of the tasks that must succeed before this one starts. ``id`` defaults to
    #: ``task-<position>``.
    id: str | None
    depends_on: list[str] | None
    #: SUBAGENT-30: a saved provider profile, named in ``subagents.provider_profiles``,
    #: this task's worker runs on. The model sees profile names, never credentials.
    provider: str | None


@dataclass(frozen=True, slots=True)
class SubagentToolSelection:
    """Tools and their effective parent policy at worker admission."""

    surface: ToolSurface
    registry: "ToolRegistry | None" = None
    policy: SubagentExecutionPolicy | None = None


def make_spawn_subagents_tool(
    parent_runner: "AgentRunnerBase",
    parent_model: str,
    tool_source: SubagentToolSelection | Callable[[], SubagentToolSelection],
    max_concurrent: int | None = None,
    subagent_settings: SubagentSettings | None = None,
    app_state: "AppState | None" = None,
    processor: "EventProcessor | None" = None,
    conv_store: "ConversationStore | None" = None,
    registry: SubagentTypeRegistry | None = None,
    retry_config: "RetryConfig | None" = None,
    usage_ledger: "UsageLedger | None" = None,
    conversation_id: str = "",
    parent_run_id: str = "",
    provider_options: Mapping[str, object] | None = None,
    approval_svc: "ApprovalBroker | None" = None,
    workspace_access: "WorkspaceAccessPolicy | None" = None,
    conversation_journal: "ConversationJournal | None" = None,
    provider: str = "unknown",
    execution_settings: "ExecutionSettings | None" = None,
    default_model: str = "",
    allowed_models: frozenset[str] | None = None,
    parent_depth: int = 0,
    parent_pool_id: str = "",
    ancestry: tuple[tuple[str, str], ...] = (),
    owner_lineage: tuple[str, ...] = (),
    provider_router: "ProviderRouter | None" = None,
    fork_source: "ForkSource | None" = None,
) -> Callable[..., object]:
    """Return a ``spawn_subagents`` @tool()-decorated function.

    Closes over *parent_runner* and *parent_model* so the tool can build
    isolated subagent workers that share the parent's LLM transport.

    The workers do not receive the parent's message history. They receive
    their task description as a new user message and optional task context in
    their role system prompt. Their aggregate is the only value returned to
    the parent turn. This keeps concurrent workers isolated while preserving
    one visible, resumable orchestration point. In a real session, worker and
    complete-pool records are also written to the shared conversation journal
    before this callable returns, protecting output if the parent is cancelled
    before it commits its tool exchange.

    Parameters
    ----------
    parent_runner:
        The parent turn's ``AgentRunnerBase`` — provides the transport.
    parent_model:
        The effective model ID string (e.g. ``"anthropic/deepseek-v4-flash"``).
    tool_source:
        The current visible tool surface and policy. A fixed selection pins
        nested workers to the generation already held by their parent.
    max_concurrent:
        Default semaphore bound.  May be overridden per call via the
        ``max_concurrent`` tool parameter.
    app_state:
        ``AppState`` used to derive each worker's isolated policy state.
        The parent state is never mutated; ``None`` in headless / test
        contexts leaves capability hooks disabled.
    processor:
        Kernel ``EventProcessor`` for emitting ``SubagentPool*`` events.
        ``None`` disables kernel event emission.
    conv_store:
        ``ConversationStore`` for appending a simple scroll-buffer summary.
        ``None`` disables scroll-buffer output.
    registry:
        ``SubagentTypeRegistry`` to look up type specs.  Defaults to
        ``DEFAULT_REGISTRY`` when ``None``.
    provider_options:
        Provider sampling/request options copied into each worker call.
    conversation_id / parent_run_id:
        Correlation identifiers used for provider conversation continuity and
        usage-ledger records.  They do not merge worker message histories.
    approval_svc:
        The parent session's approval service. Worker approvals use the
        inherited mode and are attributed to the requesting worker.
    workspace_access:
        The parent session's workspace policy, passed to child approval hooks
        for consistent path authorization.
    conversation_journal:
        The parent session's durable conversation journal. Worker results are
        recorded there before completion events are emitted, and complete pool
        results are used as the resume cache even when the reactive TUI store
        was not restored.
    fork_source:
        Where a ``fork: true`` task finds the calling agent's last provider
        request and tools (SUBAGENT-33). ``None`` leaves forking unavailable.
    """
    from lauren_ai._tools import TOOL_META, tool as _tool

    from agenthicc.subagents.pool import (
        SubagentAdmissionError,
        SubagentPool,
        SubagentTask,
        _worker_context_window,
        _worker_memory_tokens,
        _worker_effort,
        _worker_model,
    )
    from agenthicc.config import SubagentSettings
    from agenthicc.subagents.governance import (
        depth_limit_message,
        resolve_depth_tier,
        validate_depth_tiers,
    )
    from agenthicc.subagents.types import DEFAULT_REGISTRY
    from agenthicc.tools.capabilities import get_tool_capabilities, tool_read

    _registry = registry if registry is not None else DEFAULT_REGISTRY
    _settings = subagent_settings or SubagentSettings()
    _allowed_models = (
        allowed_models
        if allowed_models is not None
        else frozenset(_settings.allowed_models)
        if _settings.allowed_models is not None
        else None
    )
    _allow_call_overrides = _settings.allow_call_overrides
    requested_default_concurrency = (
        _settings.max_concurrent if max_concurrent is None else max_concurrent
    )
    if (
        isinstance(requested_default_concurrency, bool)
        or not isinstance(requested_default_concurrency, int)
        or requested_default_concurrency < 1
    ):
        raise ValueError("max_concurrent must be a positive integer")
    default_max_concurrent = min(requested_default_concurrency, _settings.max_concurrent)

    def select_tools() -> SubagentToolSelection:
        selection = tool_source() if callable(tool_source) else tool_source
        policy = selection.policy or SubagentExecutionPolicy.from_app_state(
            app_state, visible_tool_names=frozenset(map(tool_name, selection.surface.tools))
        )
        return SubagentToolSelection(selection.surface, selection.registry, policy)

    pool_depth = parent_depth + 1
    initial = select_tools()
    validate_depth_tiers(_settings, _registry, _allowed_models, initial.registry)
    continuation_registry = registry_for_session(conversation_id, conv_store)

    def scoped_selection() -> SubagentToolSelection:
        selection = select_tools()
        skill_use = current_skill_use()
        if skill_use is None:
            return selection
        surface = replace(
            selection.surface,
            tools=tuple(
                item for item in selection.surface.tools if skill_use.permitted(tool_name(item))
            ),
        )
        policy = selection.policy
        if policy is not None:
            policy = policy.restrict_by(None, allowed_tools=skill_use.visible_names)
        return SubagentToolSelection(surface, selection.registry, policy)

    def _surface(
        agent_type: str, selection: SubagentToolSelection
    ) -> tuple[list["ToolLike"], frozenset[str], str] | None:
        spec = _registry.get(agent_type)
        if spec is None:
            return None
        tools, blocked = type_surface(
            spec,
            selection.surface.tools,
            selection.registry,
            (selection.policy, spec.policy),
            resolve_depth_tier(_settings, pool_depth, agent_type),
        )
        mode = spec.policy if spec.policy is not None else selection.policy
        return tools, blocked, mode.mode_name if mode is not None else ""

    def _type_unavailable(agent_type: str, selection: SubagentToolSelection) -> str:
        """Why *agent_type* cannot do its job in this session, or ``""``."""
        surface = _surface(agent_type, selection)
        spec = _registry.get(agent_type)
        if surface is None or spec is None:
            return ""
        tools, blocked, mode_name = surface
        return unusable_reason(spec, tools, blocked, mode_name=mode_name)

    @tool_read
    @_tool()
    async def spawn_subagents(
        tasks: list[_SpawnTaskInput],
        max_concurrent: int = default_max_concurrent,
        model: str | None = None,
        effort: str | None = None,
    ) -> dict[str, object]:
        """Spawn multiple specialized subagents concurrently.

        Each subagent runs in isolation with its own memory and a filtered tool set.

        Args:
            tasks: List of task objects. Each must have:
                   - type (str): Agent type name; omit it when fork is true.
                   - task (str): Description of what this subagent should do.
                   - fork (bool, optional): start this worker from the conversation so far, with
                     your tools and instructions, instead of from nothing. It has no type and takes
                     no model, effort, provider or workflow. Costs more input than a fresh worker.
                   - context (str, optional): Additional background context.
                   - workflow (str, optional): Run an eligible named workflow.
                   - params (mapping, optional): String parameters for that workflow.
                   - id (str, optional): A name for this task (default task-<position>).
                   - provider (str, optional): a saved provider profile to run this worker on;
                     offered only when the operator lists profiles in subagents.provider_profiles.
                   - depends_on (list of str, optional): ids of tasks of this call that must
                     succeed first; their results are passed in. A task whose dependency
                     fails does not start.
                   - model (str, optional): Model for this task; operator-enabled only.
                   - effort (str, optional): Reasoning effort for this task; operator-enabled only.
            max_concurrent: Maximum number of subagents running at once; it must not exceed the configured pool limit.
            model: Optional model override; available only when the operator enables it.
            effort: Optional reasoning-effort override; available only when enabled.
        """
        if pool_depth > _settings.max_depth:
            return {
                "ok": False,
                "status": "refused",
                "error": depth_limit_message(pool_depth, _settings.max_depth),
                "depth": pool_depth,
                "parent_pool_id": parent_pool_id,
            }
        task_ceiling, concurrency_ceiling, task_limit_source, concurrency_limit_source = (
            _settings.limits_for_depth(pool_depth)
        )
        # ``max_concurrent``/``max_concurrent_used`` are added only once the
        # requested value has been validated: a refusal must not report the
        # value it refused as the one that was used.
        pool_metadata: dict[str, object] = {
            "depth": pool_depth,
            "parent_pool_id": parent_pool_id,
            "max_tasks": task_ceiling,
            "task_limit_source": task_limit_source,
            "max_concurrent_limit": concurrency_ceiling,
            "max_concurrent_limit_source": concurrency_limit_source,
            "max_active_pools": _settings.max_active_pools,
        }
        if (model is not None or effort is not None) and not _allow_call_overrides:
            return {
                "ok": False,
                "error": (
                    "Per-call model and effort overrides are disabled. PRD-197 rejects "
                    "model-supplied policy arguments; an operator must enable "
                    "subagents.allow_call_overrides first."
                ),
            }
        call_model: str | None = None
        if model is not None:
            call_model, model_error = _checked_model(model, provider, _allowed_models)
            if call_model is None:
                return {"ok": False, "error": model_error}
        call_effort: str | None = None
        if effort is not None:
            call_effort, effort_error = _checked_effort(effort)
            if call_effort is None:
                return {"ok": False, "error": effort_error}

        if not isinstance(tasks, list):
            return {"ok": False, "error": "tasks must be a list of task objects"}
        if len(tasks) > _settings.max_workers:
            return {
                "ok": False,
                "error": (f"tasks exceeds configured max_workers={_settings.max_workers}"),
            }
        if isinstance(max_concurrent, bool) or not isinstance(max_concurrent, int):
            return {"ok": False, "error": "max_concurrent must be an integer", **pool_metadata}
        if max_concurrent < 1:
            return {
                "ok": False,
                "error": "max_concurrent must be a positive integer",
                "max_concurrent_requested": max_concurrent,
                **pool_metadata,
            }
        if max_concurrent > concurrency_ceiling:
            return {
                "ok": False,
                "status": "refused",
                "error": (
                    f"requested max_concurrent={max_concurrent} exceeds configured "
                    f"max_concurrent={concurrency_ceiling} from {concurrency_limit_source}"
                ),
                "max_concurrent_requested": max_concurrent,
                **pool_metadata,
            }
        effective_max_concurrent = max_concurrent
        pool_metadata["max_concurrent"] = effective_max_concurrent
        pool_metadata["max_concurrent_used"] = effective_max_concurrent
        if len(tasks) > task_ceiling:
            return {
                "ok": False,
                "status": "refused",
                "error": (
                    f"Subagent task limit exceeded at depth {pool_depth}: requested {len(tasks)}, "
                    f"limit {task_ceiling} from {task_limit_source}. Raise that setting to admit "
                    "more tasks."
                ),
                "tasks_requested": len(tasks),
                "task_limit_source": task_limit_source,
                **pool_metadata,
            }

        # Validate and convert task dicts into SubagentTask dataclasses.
        subagent_tasks: list[SubagentTask] = []
        requested_workflows: dict[str, tuple[str, object]] = {}
        for i, raw in enumerate(tasks):
            if not isinstance(raw, dict):
                return {
                    "ok": False,
                    "error": f"tasks[{i}] must be a dict with 'type' and 'task' keys",
                }
            raw_mapping: Mapping[str, object] = raw
            agent_type = str(raw_mapping.get("type") or raw_mapping.get("agent_type") or "").strip()
            task_desc = str(raw_mapping.get("task") or raw_mapping.get("task_description") or "")
            context = str(raw_mapping.get("context") or "")
            raw_fork = raw_mapping.get("fork")
            if raw_fork is not None and not isinstance(raw_fork, bool):
                return {"ok": False, "error": f"tasks[{i}].fork must be true or false"}
            is_fork = raw_fork is True
            if is_fork:
                # SUBAGENT-33: a fork is the caller, so it has no role, and what changes the
                # request prefix (model, effort, provider) or replaces the worker (workflow)
                # cannot be combined with it.
                if agent_type:
                    return _fork_refusal(
                        "fork_has_no_type", f"tasks[{i}]: a fork has no type; remove 'type'"
                    )
                for conflicting in ("workflow", "params", "model", "effort", "provider"):
                    if raw_mapping.get(conflicting) is not None:
                        return _fork_refusal(
                            "fork_option_conflict",
                            f"tasks[{i}].{conflicting} cannot be combined with fork: a fork "
                            "repeats the caller's model, effort and provider so that its history "
                            "can be read from the provider's cache",
                        )
                agent_type = FORK_TYPE
            if not agent_type:
                return {"ok": False, "error": f"tasks[{i}] missing 'type' field"}
            if not task_desc:
                return {"ok": False, "error": f"tasks[{i}] missing 'task' field"}
            if not is_fork and agent_type not in _registry:
                known = ", ".join(_known_type_names(_registry))
                return {
                    "ok": False,
                    "error": f"Unknown agent type {agent_type!r}. Known types: {known}",
                }
            raw_provider = raw_mapping.get("provider")
            task_provider: str | None = None
            task_route: ProviderRoute | None = None
            if raw_provider is not None:
                if not isinstance(raw_provider, str) or not raw_provider.strip():
                    return {"ok": False, "error": f"tasks[{i}].provider must be a profile name"}
                task_provider = raw_provider.strip()
                if provider_router is None or not provider_router.allowed:
                    return {
                        "ok": False,
                        "status": "refused",
                        "error_code": "provider_not_allowed",
                        "error": (
                            f"tasks[{i}].provider: workers cannot use another provider; an "
                            "operator must list profiles in subagents.provider_profiles first"
                        ),
                    }
                chosen = provider_router.route(task_provider)
                if isinstance(chosen, ProviderRefusal):
                    return {
                        "ok": False,
                        "status": "refused",
                        "error_code": chosen.code,
                        "error": f"tasks[{i}].provider: {chosen.message}",
                    }
                task_route = chosen
            # The call-wide model names a model of the session provider, so it never
            # crosses to a worker on another one; the effort ladder is shared.
            task_model = call_model if task_route is None else None
            task_effort = call_effort
            for field_name in ("model", "effort"):
                raw_value = raw_mapping.get(field_name)
                if raw_value is None:
                    continue
                if not _allow_call_overrides:
                    return {
                        "ok": False,
                        "error": (
                            f"tasks[{i}].{field_name}: per-task model and effort overrides are "
                            "disabled; an operator must enable subagents.allow_call_overrides "
                            "first."
                        ),
                    }
                if not isinstance(raw_value, str):
                    return {"ok": False, "error": f"tasks[{i}].{field_name} must be a string"}
                if field_name == "model":
                    task_model, task_error = _checked_model(
                        raw_value,
                        task_route.provider if task_route is not None else provider,
                        _allowed_models,
                    )
                    rejected = task_model is None
                else:
                    task_effort, task_error = _checked_effort(raw_value)
                    rejected = task_effort is None
                if rejected:
                    return {"ok": False, "error": f"tasks[{i}].{field_name}: {task_error}"}
            raw_id = raw_mapping.get("id")
            if raw_id is not None and not isinstance(raw_id, str):
                return {"ok": False, "error": f"tasks[{i}].id must be a string"}
            task_id = raw_id.strip() if raw_id is not None else f"task-{i}"
            raw_needs = raw_mapping.get("depends_on")
            if raw_needs is not None and (
                not isinstance(raw_needs, list)
                or not all(isinstance(item, str) for item in raw_needs)
            ):
                return {"ok": False, "error": f"tasks[{i}].depends_on must be a list of task ids"}
            needs = tuple(item.strip() for item in raw_needs) if raw_needs else ()
            subagent_tasks.append(
                SubagentTask(
                    task_id=task_id,
                    agent_type=agent_type,
                    task_description=task_desc,
                    context=context,
                    model=task_model,
                    effort=task_effort,
                    depends_on=needs,
                    provider=task_provider,
                )
            )
            workflow_name = raw_mapping.get("workflow")
            if workflow_name is not None:
                if not isinstance(workflow_name, str) or not workflow_name.strip():
                    return {"ok": False, "error": f"tasks[{i}].workflow must be a name"}
                requested_workflows[task_id] = (
                    workflow_name.strip(),
                    raw_mapping.get("params"),
                )
            elif raw_mapping.get("params") is not None:
                return {"ok": False, "error": f"tasks[{i}].params requires a workflow"}

        if not subagent_tasks:
            return {"ok": False, "error": "tasks list is empty", **pool_metadata}
        graph_refusal = validate_dependencies(
            [task.task_id for task in subagent_tasks],
            {task.task_id: task.depends_on for task in subagent_tasks},
            frozenset(requested_workflows),
        )
        if graph_refusal is not None:
            return {
                "ok": False,
                "status": "refused",
                "error_code": graph_refusal.code,
                "error": f"{graph_refusal.code}: {graph_refusal.message}",
                "task_ids": list(graph_refusal.task_ids),
                **pool_metadata,
            }

        # SUBAGENT-13: refuse a type that cannot do its job in this session
        # before any worker, panel row, ledger entry or provider call exists.
        spawn_selection = scoped_selection()
        spawn_surface = spawn_selection.surface
        spawn_policy = spawn_selection.policy
        if requested_workflows:
            from agenthicc.workflows.stack_tools import current_workflow_tools

            scope = current_workflow_tools()
            for index, task in enumerate(subagent_tasks):
                request = requested_workflows.get(task.task_id)
                if request is None:
                    continue
                workflow_name, arguments = request
                spec = _registry.get(task.agent_type)
                assert spec is not None
                surface = _surface(task.agent_type, spawn_selection)
                assert surface is not None
                tools, blocked, _ = surface
                picked: WorkflowTaskAdmission
                if scope is None or scope.worker_runtime is None:
                    picked = WorkflowTaskRefusal(
                        workflow_name,
                        "workflow_runtime_unavailable",
                        "This agent has no active workflow runtime.",
                    )
                else:
                    picked = workflow_task_admission(
                        workflow_name,
                        arguments,
                        scope.registry,
                        scope.worker_runtime.config.cfg,
                        blocked,
                        can_write=any(
                            _is_mutating_tool(tool) and not (get_tool_capabilities(tool) & blocked)
                            for tool in tools
                        ),
                    )
                if isinstance(picked, WorkflowTaskSelection):
                    subagent_tasks[index] = replace(task, workflow=picked)
                else:
                    subagent_tasks[index] = replace(task, workflow_refusal=picked)
        unavailable: dict[str, str] = {}
        for requested_type in dict.fromkeys(
            task.agent_type for task in subagent_tasks if task.task_id not in requested_workflows
        ):
            reason = _type_unavailable(requested_type, spawn_selection)
            if reason:
                unavailable[requested_type] = reason
        if unavailable:
            return {
                "ok": False,
                "status": "refused",
                "error": "; ".join(unavailable.values()),
                "unavailable_types": list(unavailable),
                **pool_metadata,
            }

        for task in subagent_tasks:
            signature = (task.agent_type, task.task_description)
            if signature in ancestry:
                chain = (*ancestry, signature)
                rendered_chain = " -> ".join(
                    f"{agent_type}: {description[:120]}" for agent_type, description in chain
                )
                return {
                    "ok": False,
                    "status": "refused",
                    "error": f"Repeated subagent task in ancestry: {rendered_chain}",
                    "ancestry": rendered_chain,
                    **pool_metadata,
                }

        pool_metadata["tasks_used"] = len(subagent_tasks)

        # PRD-124 Phase 4: check resume cache before spawning. The fingerprint
        # includes type, task, and context, while remaining order-insensitive.
        # Routing and permission changes invalidate cached worker results.
        effective_routing: dict[str, dict[str, object]] = {}
        type_policy_revisions: dict[str, str] = {}
        for agent_type in sorted({task.agent_type for task in subagent_tasks}):
            spec = _registry.get(agent_type)
            if spec is None:
                continue
            type_policy_revisions[agent_type] = _type_policy_revision(spec)
            worker_model = _worker_model(
                spec,
                parent_model=parent_model,
                default_model=default_model,
                task_model=None,
            )
            context_window = _worker_context_window(worker_model, execution_settings)
            memory_tokens = _worker_memory_tokens(
                spec,
                default_context=_settings.default_context,
                context_window=context_window,
                execution_settings=execution_settings,
            )
            tier = resolve_depth_tier(_settings, pool_depth, agent_type)
            surface = _surface(agent_type, spawn_selection)
            assert surface is not None
            tools, blocked, _ = surface
            effective_routing[agent_type] = {
                "model": worker_model,
                "effort": _worker_effort(
                    spec,
                    default_effort=_settings.default_effort,
                    task_effort=None,
                    provider_options=provider_options or {},
                ),
                "context": memory_tokens,
                "context_window": context_window,
                "output_schema": spec.output_schema,
                "tools": sorted(map(tool_name, tools)),
                "blocked_capabilities": sorted(blocked),
                "allowed_models": sorted(tier.allowed_models or _allowed_models or ()),
            }
        routing_policy: dict[str, object] = {
            "provider": provider,
            "parent_model": parent_model,
            "default_model": default_model,
            "default_effort": _settings.default_effort,
            "default_context": _settings.default_context,
            "allowed_models": sorted(_allowed_models) if _allowed_models is not None else None,
            "allow_call_overrides": _allow_call_overrides,
            "depth": pool_depth,
            "max_depth": _settings.max_depth,
            "max_tasks": task_ceiling,
            "max_concurrent": effective_max_concurrent,
            "ancestry": ancestry,
            "types": effective_routing,
        }
        routing_policy["tool_surface_generation"] = spawn_surface.generation
        used_profiles = sorted({task.provider for task in subagent_tasks if task.provider})
        if used_profiles and provider_router is not None:
            # The profile, its provider and its model only: never a credential.
            routes = {
                name: (route.provider, route.model)
                for name in used_profiles
                if isinstance(route := provider_router.route(name), ProviderRoute)
            }
            routing_policy["provider_routes"] = routes
        fp = _tasks_fingerprint(
            subagent_tasks,
            policy_revision=(spawn_policy.policy_revision if spawn_policy else ""),
            routing_policy=routing_policy,
            type_policy_revisions=type_policy_revisions,
        )
        expected_values = sum(
            1
            for task in subagent_tasks
            if (spec := _registry.get(task.agent_type)) is not None
            and spec.output_schema is not None
        )
        if conversation_journal is not None and parent_run_id:
            previous = conversation_journal.find_subagent_pool(parent_run_id, fp)
            if previous is not None:
                status = previous.get("status")
                if status in {"completed", "stopped", "interrupted", "cancelled"}:
                    total_value = previous.get("total", len(subagent_tasks))
                    succeeded_value = previous.get("succeeded", 0)
                    failed_value = previous.get("failed", len(subagent_tasks))
                    total = total_value if isinstance(total_value, int) else len(subagent_tasks)
                    succeeded = succeeded_value if isinstance(succeeded_value, int) else 0
                    failed = failed_value if isinstance(failed_value, int) else len(subagent_tasks)
                    text = previous.get("text", "")
                    values = _validated_cached_values(previous.get("values"), _registry)
                    if status != "completed" or failed != 0 or len(values) == expected_values:
                        pool_id = str(previous.get("pool_id", ""))
                        return {
                            "ok": status == "completed" and failed == 0,
                            "status": str(status),
                            "pool_id": pool_id,
                            "parent_messages": [
                                update.as_tool_data()
                                for update in journal_parent_updates(
                                    conversation_journal, frozenset({pool_id})
                                )
                            ],
                            "total": total,
                            "succeeded": succeeded,
                            "failed": failed,
                            "error": ("" if failed == 0 else f"{failed} subagent(s) failed"),
                            "results": text if isinstance(text, str) else "",
                            "values": values,
                            **pool_metadata,
                        }
                stored_receipt = previous.get("tool_result")
                if isinstance(stored_receipt, dict):
                    return dict(stored_receipt)
                return {
                    "ok": False,
                    "status": "in_progress",
                    "pool_id": str(previous.get("pool_id", "")),
                    "total": len(subagent_tasks),
                    "succeeded": 0,
                    "failed": 0,
                    "results": "This logical turn already started this subagent pool.",
                }

        cached = (
            _find_cached_result(conv_store, fp, journal=conversation_journal)
            if not requested_workflows
            else None
        )
        if cached is not None:
            cached_values = _find_cached_values(
                conv_store,
                fp,
                _registry,
                journal=conversation_journal,
            )
            if len(cached_values) != expected_values:
                cached = None
        if cached is not None:
            if conv_store is not None:
                conv_store.append_event(
                    "system",
                    {
                        "text": f"◈ Resumed: using cached subagent results ({len(subagent_tasks)} tasks)"
                    },
                )
            return {
                "ok": True,
                "pool_id": "cached",
                "total": len(subagent_tasks),
                "succeeded": len(subagent_tasks),
                "failed": 0,
                "error": "",
                "results": cached,
                "values": cached_values,
                **pool_metadata,
            }

        if used_profiles:
            ceiling = await _provider_ceiling(used_profiles, spawn_policy, approval_svc)
            if ceiling is not None:
                return {**ceiling, **pool_metadata}

        fork_base: ForkBase | None = None
        if any(task.agent_type == FORK_TYPE for task in subagent_tasks):
            from agenthicc.subagents.fork import ForkBase as _ForkBase

            captured = fork_source.capture() if fork_source is not None else None
            if not isinstance(captured, _ForkBase):
                return _fork_refusal(
                    "fork_unavailable",
                    captured.message
                    if captured is not None
                    else "this agent cannot be forked from here",
                )
            fork_base = captured

        pool = SubagentPool(
            tasks=subagent_tasks,
            parent_runner=parent_runner,
            parent_model=parent_model,
            tool_surface=spawn_surface,
            max_concurrent=effective_max_concurrent,
            app_state=app_state,
            processor=processor,
            conv_store=conv_store,
            registry=_registry,
            tool_registry=spawn_selection.registry,
            retry_config=retry_config,
            usage_ledger=usage_ledger,
            conversation_id=conversation_id,
            parent_run_id=parent_run_id,
            provider_options=provider_options,
            approval_svc=approval_svc,
            workspace_access=workspace_access,
            conversation_journal=conversation_journal,
            task_fingerprint=fp,
            policy=spawn_policy,
            provider=provider,
            default_model=default_model,
            default_effort=_settings.default_effort,
            default_context=_settings.default_context,
            execution_settings=execution_settings,
            allowed_models=_allowed_models,
            depth=pool_depth,
            parent_pool_id=parent_pool_id,
            max_depth=_settings.max_depth,
            max_tasks=task_ceiling,
            max_tasks_source=task_limit_source,
            max_active_pools=_settings.max_active_pools,
            ancestry=ancestry,
            owner_lineage=owner_lineage,
            subagent_settings=_settings,
            max_workers=_settings.max_workers,
            stop_grace_s=_settings.stop_grace_s,
            provider_router=provider_router,
            fork_base=fork_base,
        )
        from agenthicc.memory.journal import persist_journal_record
        from agenthicc.runners.agent_turn_context import (
            current_background_task_owner,
            current_notice_source,
            current_session_interactive,
        )

        from agenthicc.runners.workflow_execution_context import current_workflow_run_id
        from agenthicc.subagents.phase import current_phase_pools

        phase = current_phase_pools()
        task_owner = current_background_task_owner()
        mode = current_spawn_mode(_settings, conversation_journal)
        pool.detach_available = (
            mode == "foreground"
            and task_owner is not None
            and conversation_journal is not None
            and (current_workflow_run_id() is None or (phase is not None and phase.available))
        )
        communication = pool.communication
        backgrounded = False
        ready: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()

        async def detach(status: Literal["running", "backgrounded"]) -> dict[str, object]:
            nonlocal backgrounded
            assert conversation_journal is not None and task_owner is not None
            background_receipt: dict[str, object] = {
                "ok": True,
                "status": status,
                "pool_id": pool.pool_id,
                "total": len(subagent_tasks),
                "succeeded": 0,
                "failed": 0,
                "error": "",
                "workers": [
                    {"worker_id": worker.worker_id, "label": worker.label}
                    for worker in pool.state.workers
                ],
                "results": background_receipt_text(pool.pool_id, len(subagent_tasks)),
                **pool_metadata,
            }
            await persist_journal_record(
                conversation_journal.subagent_pool_backgrounded,
                pool_id=pool.pool_id,
                tool_result=background_receipt,
                notify_parent_updates=current_notice_source() is not None and not owner_lineage,
            )
            backgrounded = True
            pool.disable_detach()
            if communication is not None:
                policy = _settings.on_clarification_for(interactive=current_session_interactive())
                if policy == "fail":
                    await communication.refuse_parent_questions("unanswerable_in_background")
                continuation_registry.mark_backgrounded(pool.pool_id)
            return background_receipt

        async def start_in_background() -> None:
            ready.set_result(await detach("running"))

        run_pool = pool.run(on_running=start_in_background) if mode == "background" else pool.run()
        if task_owner is None:
            pool_task = asyncio.create_task(run_pool, name=f"subagent-pool-{pool.pool_id}")
        else:
            pool_task = task_owner.start(run_pool, name=f"subagent-pool-{pool.pool_id}")
        if communication is not None:
            continuation_registry.register(
                PoolHandle(
                    pool_id=pool.pool_id,
                    conversation_id=conversation_id,
                    broker=communication,
                    task=cast(asyncio.Task[object], pool_task),
                    pool=pool,
                    lineage=owner_lineage,
                    phase_owner=pool.phase_owner,
                )
            )
            # Its workers can now reach the workers of related pools (COMM-04).
            communication.directory = PoolDirectory(continuation_registry, conversation_id)
        foreground = mode == "foreground"
        pending_task = (
            asyncio.create_task(communication.wait_for_pending())
            if foreground and communication is not None
            else None
        )
        background_task = (
            asyncio.create_task(pool.wait_for_background_request())
            if pool.detach_available
            else None
        )
        waiters: set[asyncio.Future[object]] = {cast(asyncio.Future[object], pool_task)}
        for watcher in (pending_task, background_task, ready if not foreground else None):
            if watcher is not None:
                waiters.add(cast(asyncio.Future[object], watcher))
        try:
            done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            if ready in done:
                return ready.result()
            if background_task in done and not pool_task.done():
                return await detach("backgrounded")
            if (
                pending_task in done
                and not pool_task.done()
                and communication is not None
                and (questions := communication.pending_questions(recipient="main"))
            ):
                return {
                    "ok": False,
                    "status": "awaiting_clarification",
                    "pool_id": pool.pool_id,
                    "pending_questions": questions,
                    "parent_messages": communication.parent_updates(),
                    "total": len(subagent_tasks),
                    "succeeded": 0,
                    "failed": 0,
                    "results": "A subagent needs clarification. Answer it with answer_subagent, then collect_subagent_results.",
                    **pool_metadata,
                }
            result = await pool_task
        except asyncio.CancelledError:
            if not backgrounded and not pool_task.done():
                pool_task.cancel()
                await asyncio.gather(pool_task, return_exceptions=True)
            raise
        except SubagentAdmissionError as exc:
            if not backgrounded and not pool_task.done():
                pool_task.cancel()
                await asyncio.gather(pool_task, return_exceptions=True)
            return {
                "ok": False,
                "status": "refused",
                "pool_id": pool.pool_id,
                "error": str(exc),
                "results": "",
                **pool_metadata,
            }
        except Exception:
            if not backgrounded and not pool_task.done():
                pool_task.cancel()
                await asyncio.gather(pool_task, return_exceptions=True)
            raise
        finally:
            for watcher in (background_task, pending_task):
                if watcher is not None and not watcher.done():
                    watcher.cancel()
            await asyncio.gather(
                *(watcher for watcher in (background_task, pending_task) if watcher is not None),
                return_exceptions=True,
            )

        structured_values: list[Mapping[str, object]] = [value for value in result.values]
        # Only a completely successful pool is a safe resume cache entry.
        # Caching a partial result would make a resumed call silently reuse a
        # failed outcome and report it as successful.
        if conversation_journal is not None and result.failed == 0:
            # This write is deliberately separate from the parent tool
            # exchange. The parent runner commits that exchange after this
            # callable returns; persisting here closes the cancellation window
            # and makes the result available to a resumed session.
            conversation_journal.subagent_pool_result(
                pool_id=result.pool_id,
                fingerprint=fp,
                total=result.total,
                succeeded=result.succeeded,
                failed=result.failed,
                text=result.text,
                values=structured_values,
            )
        if conv_store is not None and result.failed == 0:
            conv_store.append_event(
                "subagent_pool_result",
                {
                    "fingerprint": fp,
                    "text": result.text,
                    "total": result.total,
                    "succeeded": result.succeeded,
                    "failed": result.failed,
                    "values": structured_values,
                },
            )

        return {
            "ok": result.failed == 0,
            "status": "completed" if result.failed == 0 else "failed",
            "pool_id": result.pool_id,
            "total": result.total,
            "succeeded": result.succeeded,
            "failed": result.failed,
            "error": "" if result.failed == 0 else f"{result.failed} subagent(s) failed",
            "results": result.text,
            "parent_messages": communication.parent_updates() if communication is not None else [],
            "values": structured_values,
            "usage": result.usage.to_dict(),
            **(
                {"workflow_returns": list(result.workflow_returns)}
                if result.workflow_returns
                else {}
            ),
            **pool_metadata,
        }

    metadata = cast("ToolMeta", vars(spawn_subagents)[TOOL_META])
    _augment_type_schema(
        metadata,
        _registry,
        allow_call_overrides=_allow_call_overrides,
        provider_profiles=provider_router.allowed if provider_router is not None else (),
    )
    base_description = metadata.description
    from agenthicc.runners.workflow_execution_context import current_workflow_run_id
    from agenthicc.subagents.phase import current_phase_pools

    spawn_mode = current_spawn_mode(_settings, conversation_journal)
    phase = current_phase_pools()
    phase_fallback = (
        _settings.spawn_mode == "background"
        and current_workflow_run_id() is not None
        and (phase is None or not phase.available)
    )
    described: SubagentToolSelection | None = None

    def refresh_catalog() -> bool:
        nonlocal described
        selection = scoped_selection()
        if selection == described:
            return False
        descriptions = []
        for name in _registry.names():
            spec = _registry.get(name)
            surface = _surface(name, selection)
            if spec is None or surface is None:
                continue
            tools, blocked, mode = surface
            refusal = unusable_reason(spec, tools, blocked, mode_name=mode)
            tag = (
                f"unavailable in this session: {refusal}"
                if refusal
                else ", ".join(tool_tags(tools, blocked))
            )
            text = spec.description or "No description provided."
            descriptions.append(f"- {name} [{tag}]: {text}")
        description = _spawn_description(
            base_description, spawn_mode, descriptions, phase_fallback=phase_fallback
        )
        described = selection
        if description == metadata.description:
            return False
        metadata.description = description
        metadata.parameters = {**metadata.parameters, "description": description}
        return True

    refresh_catalog()
    spawn_subagents.__dict__["__agenthicc_refresh_catalog__"] = refresh_catalog
    # The turn runner registers these alongside spawn_subagents.  Attaching
    # them keeps this factory backwards compatible for lightweight callers that
    # only need the original callable.
    communication_tools = make_parent_communication_tools(
        continuation_registry,
        conversation_id,
        conversation_journal,
        collect_wait_max_s=_settings.collect_wait_max_s,
        owner=owner_lineage[-1] if owner_lineage else "",
        current_policy=lambda: scoped_selection().policy,
    )
    # The shared agent-turn runner already injects this factory into every
    # workflow. Attach the durable worktree worker alongside the existing
    # parent/subagent communication tools so custom workflows receive it too,
    # without creating a second injection path in the runner.
    if workspace_access is not None:
        from agenthicc.worktrees.agent_tool import (
            make_spawn_worker_agents_tool,
        )

        # A goal run has a product-level ID that is distinct from the current
        # provider turn ID. Resolve it from the durable main-session link so
        # every workflow-wide worker manifest is correlated with the same run,
        # including workers summoned by custom workflows. Ordinary sessions
        # intentionally receive an empty run ID and remain PRD-203 compatible.
        goal_run_id = ""
        if conversation_id:
            try:
                from agenthicc.runs import RunStore

                goal_run_id = next(
                    (
                        run.run_id
                        for run in RunStore().list()
                        if run.main_session_id == conversation_id
                    ),
                    "",
                )
            except (OSError, ValueError):
                goal_run_id = ""

        communication_tools.append(
            make_spawn_worker_agents_tool(
                repository=workspace_access.scope.primary_root,
                parent_session_id=conversation_id or parent_run_id,
                run_id=goal_run_id,
                max_parallel_tasks=max(1, default_max_concurrent),
                workspace_access=workspace_access,
            )
        )
    # Metadata on a tool function object; callables have no typed attributes.
    spawn_subagents.__dict__["__agenthicc_subagent_communication_tools__"] = communication_tools
    return spawn_subagents


# ── resume helpers ────────────────────────────────────────────────────────────


def _type_policy_revision(spec: SubagentTypeSpec) -> str:
    """Fingerprint a registered type's effective and declared permissions."""
    policy_revision = spec.policy.policy_revision if spec.policy is not None else ""
    permissions = spec.permissions
    if permissions is None:
        return policy_revision
    permission_data: dict[str, object] = {
        "deny_tools": sorted(permissions.deny_tools),
        "deny_capabilities": sorted(permissions.deny_capabilities),
        "require_approval": sorted(permissions.require_approval),
        "workspace_paths": (
            sorted(permissions.workspace_paths) if permissions.workspace_paths is not None else None
        ),
    }
    payload = {"policy_revision": policy_revision, "permissions": permission_data}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, sort_keys=True).encode()
    ).hexdigest()[:24]


def _tasks_fingerprint(
    tasks: list[SubagentTask],
    policy_revision: str = "",
    routing_policy: Mapping[str, object] | None = None,
    type_policy_revisions: Mapping[str, str] | None = None,
) -> str:
    """Hash complete task inputs in an order-insensitive form.

    Context is part of a worker's effective prompt.  Ignoring it caused a
    resumed call with the same short task but different parent findings to
    reuse stale output.  The explicit object shape also makes future key
    additions less error-prone than positional tuples.
    """
    needed = {name for item in tasks for name in item.depends_on}
    entries: list[dict[str, object]] = [
        {
            "type": agent_type,
            "task": task,
            "context": context,
            # The task's own routing (SUBAGENT-28), resolved against the call-wide values.
            "model": model,
            "effort": effort,
            # The graph (SUBAGENT-29): only a task in an edge is named, so a call
            # without dependencies keeps its order-insensitive, position-free hash.
            "id": task_id,
            "depends_on": list(depends_on),
            "provider": provider_profile,
            "type_policy_revision": (type_policy_revisions or {}).get(agent_type, ""),
        }
        for agent_type, task, context, model, effort, task_id, depends_on, provider_profile in sorted(
            (
                item.agent_type,
                item.task_description,
                item.context,
                item.model or "",
                item.effort or "",
                item.task_id if item.depends_on or item.task_id in needed else "",
                item.depends_on,
                item.provider or "",
            )
            for item in tasks
        )
    ]
    entries.append({"policy_revision": policy_revision})
    if routing_policy is not None:
        entries.append({"routing_policy": dict(routing_policy)})
    return hashlib.md5(
        json.dumps(entries, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:16]


def _cached_pool_count(value: object) -> int | None:
    """Parse a persisted pool count without assuming its dynamic JSON type."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _find_cached_result(
    conv_store: "ConversationStore | None",
    fingerprint: str,
    *,
    journal: "ConversationJournal | None" = None,
) -> str | None:
    """Find a matching complete result in durable journal or UI projection.

    Returns the cached ``text`` string when found, or ``None``.
    This enables the resume path: when a session is restored and ``spawn_subagents``
    is called again with the same tasks, the previous result is reused instead of
    re-executing all workers.
    """
    if journal is not None:
        try:
            for record in reversed(journal.fold_subagent_pool_results()):
                if record.get("fingerprint") == fingerprint:
                    return str(record.get("text", ""))
        except (AttributeError, OSError, TypeError, ValueError):
            # A legacy/lightweight journal double may not expose the auxiliary
            # projection. Fall through to the reactive compatibility path.
            pass
    if conv_store is None:
        return None
    try:
        turn_list = conv_store.turns()
    except Exception:  # noqa: BLE001
        return None
    for turn in reversed(turn_list):
        for ev in reversed(turn.events):
            if ev.kind == "subagent_pool_result":
                payload = ev.payload
                if payload.get("fingerprint") == fingerprint:
                    # Pre-PRD-124 records did not include ``failed``.  For
                    # those records, the legacy succeeded/total pair is the
                    # next-best signal; records with an explicit failure are
                    # never eligible for replay.
                    if payload.get("failed", 0):
                        continue
                    total = payload.get("total")
                    succeeded = payload.get("succeeded")
                    if total is not None and succeeded is not None:
                        total_count = _cached_pool_count(total)
                        succeeded_count = _cached_pool_count(succeeded)
                        if (
                            total_count is None
                            or succeeded_count is None
                            or succeeded_count < total_count
                        ):
                            continue
                    return str(payload.get("text", ""))
    return None


def _validated_cached_values(
    raw_values: object,
    registry: SubagentTypeRegistry,
) -> list[dict[str, object]]:
    """Project and revalidate structured values against the active registry."""
    if not isinstance(raw_values, list):
        return []
    projected_values: list[dict[str, object]] = []
    for raw in raw_values:
        if not isinstance(raw, Mapping):
            return []
        agent_type = raw.get("agent_type")
        raw_value = raw.get("value")
        spec = registry.get(agent_type) if isinstance(agent_type, str) else None
        if spec is None or spec.output_schema is None or not isinstance(raw_value, Mapping):
            return []
        try:
            value = _redact_result_value(project_result_value(raw_value))
            validate_result_value(spec.output_schema, value)
        except (TypeError, ValueError):
            return []
        projected_values.append({**raw, "value": value})
    return projected_values


def _find_cached_values(
    conv_store: "ConversationStore | None",
    fingerprint: str,
    registry: SubagentTypeRegistry,
    *,
    journal: "ConversationJournal | None" = None,
) -> list[dict[str, object]]:
    """Load and revalidate structured values paired with a cached pool result."""
    candidates: list[object] = []
    if journal is not None:
        try:
            candidates.extend(reversed(journal.fold_subagent_pool_results()))
        except (AttributeError, OSError, TypeError, ValueError):
            pass
    if conv_store is not None:
        try:
            for turn in reversed(conv_store.turns()):
                for event in reversed(turn.events):
                    if event.kind == "subagent_pool_result":
                        candidates.append(event.payload)
        except Exception:  # noqa: BLE001
            pass

    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("fingerprint") != fingerprint:
            continue
        if candidate.get("failed", 0):
            continue
        values = _validated_cached_values(candidate.get("values", []), registry)
        if values:
            return values
        raw_values = candidate.get("values", [])
        if raw_values == []:
            return []
    return []


def _fork_refusal(code: str, message: str) -> dict[str, object]:
    """The spawn result for a fork the call cannot have (SUBAGENT-33)."""
    return {
        "ok": False,
        "status": "refused",
        "error_code": code,
        "error": f"{code}: {message}",
    }


def _known_type_names(registry: SubagentTypeRegistry) -> list[str]:
    """Return the canonical names exposed by this session's registry."""
    return registry.names()


def _augment_type_schema(
    metadata: "ToolMeta",
    registry: SubagentTypeRegistry,
    *,
    allow_call_overrides: bool,
    provider_profiles: tuple[str, ...] = (),
) -> None:
    """Add the session's type enum and operator-enabled routing inputs."""
    parameters = metadata.parameters
    input_schema = parameters.get("input_schema")
    if not isinstance(input_schema, dict):
        return
    properties = input_schema.get("properties")
    if not isinstance(properties, dict):
        return
    required = input_schema.get("required")
    if isinstance(required, list):
        input_schema["required"] = [name for name in required if name not in {"model", "effort"}]
    if not allow_call_overrides:
        properties.pop("model", None)
        properties.pop("effort", None)
    else:
        model_schema = properties.get("model")
        if isinstance(model_schema, dict):
            model_schema["description"] = (
                "Operator-enabled model override; must match the active provider and allow-list."
            )
        effort_schema = properties.get("effort")
        if isinstance(effort_schema, dict):
            effort_schema["enum"] = list(_EFFORTS)
            effort_schema["description"] = "Operator-enabled reasoning-effort override."
    tasks = properties.get("tasks")
    if not isinstance(tasks, dict):
        return
    item_schema = tasks.get("items")
    if not isinstance(item_schema, dict):
        return
    item_properties = item_schema.get("properties")
    if not isinstance(item_properties, dict):
        return
    # Lauren-ai's current TypedDict schema walker marks every annotated key as
    # required, even when the annotation is Optional.  ``context`` is a
    # supported optional input, so repair that generated boundary here rather
    # than forcing providers to send an empty context string.
    required = item_schema.get("required")
    if isinstance(required, list):
        item_schema["required"] = [
            name
            for name in required
            if name
            not in {
                "type",
                "fork",
                "context",
                "workflow",
                "params",
                "model",
                "effort",
                "id",
                "depends_on",
                "provider",
            }
        ]
    if not allow_call_overrides:
        item_properties.pop("model", None)
        item_properties.pop("effort", None)
    else:
        task_model_schema = item_properties.get("model")
        if isinstance(task_model_schema, dict):
            task_model_schema["description"] = (
                "Operator-enabled model for this task; overrides the call's model and must "
                "match the active provider and allow-list."
            )
        task_effort_schema = item_properties.get("effort")
        if isinstance(task_effort_schema, dict):
            task_effort_schema["enum"] = list(_EFFORTS)
            task_effort_schema["description"] = (
                "Operator-enabled reasoning effort for this task; overrides the call's effort."
            )
    if not provider_profiles:
        item_properties.pop("provider", None)
    else:
        provider_schema = item_properties.get("provider")
        if isinstance(provider_schema, dict):
            provider_schema["enum"] = list(provider_profiles)
            provider_schema["description"] = (
                "Run this task's worker on a saved provider profile instead of the session "
                "provider. The task and its context are sent to that provider; its model is the "
                "profile's unless the task names one. The worker cannot spawn its own pool."
            )
    type_schema = item_properties.get("type")
    if isinstance(type_schema, dict):
        type_schema["enum"] = _known_type_names(registry)


def _spawn_description(
    base_description: str, mode: SpawnMode, descriptions: list[str], *, phase_fallback: bool
) -> str:
    mode_text = (
        "Returns a receipt when the pool starts. Continue working or end the turn. "
        "Collect only after a notice; do not poll, sleep, redo work, or guess results."
        if mode == "background"
        else "Blocks until the pool finishes and returns the aggregated results."
    )
    if phase_fallback:
        mode_text += " Background delivery or collection is unavailable in this phase."
    description = f"{base_description}\n\n{mode_text}\n\n{_PARALLEL_GUIDANCE}"
    if descriptions:
        description += "\n\nAvailable subagent types:\n" + "\n".join(descriptions)
    return description
