"""WorkflowRunner — executes phase-based workflows (PRD-87, PRD-94, PRD-95)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
import uuid
from typing import TYPE_CHECKING

from agenthicc.runners.failure_kinds import reported_failure
from agenthicc.workflows.base_runner import BaseWorkflowRunner

if TYPE_CHECKING:
    from agenthicc.runners.agent_turn_context import AgentTurnOptions
    from agenthicc.tools.base import ToolLike
    from agenthicc.workflows.config import WorkflowConfig
    from agenthicc.workflows.plugin import (
        PhaseOutput,
        PhaseSpec,
        WorkflowContext,
        WorkflowPlugin,
        WorkflowRun,
    )
    from agenthicc.tui.runtime.mode_manager import ModeManager
    from lauren_ai._memory import ShortTermMemory

log = logging.getLogger(__name__)


def _text_value(value: object, fallback: str) -> str:
    """Read an optional workflow callback value without trusting open data."""
    return value if isinstance(value, str) else fallback


class WorkflowRunner(BaseWorkflowRunner):
    """Executes a phase-based workflow (PRD-116).

    Parameters
    ----------
    plugin_cls:
        The ``WorkflowPlugin`` subclass describing phases and transitions.
    config:
        A ``WorkflowConfig`` holding all session-scoped singletons.
    mode_manager:
        Optional ``ModeManager`` for per-phase mode overrides (PRD-91).
    """

    def __init__(
        self,
        plugin_cls: type[WorkflowPlugin],
        config: WorkflowConfig,
        mode_manager: ModeManager | None = None,
    ) -> None:
        self._plugin = plugin_cls
        self._cfg = config  # WorkflowConfig; AgenthiccConfig via self._cfg.cfg
        self._mode_manager = mode_manager

        # Derive the raw API model string from the transport config (primary)
        # falling back to cfg.execution.effective_model() (secondary).
        _transport_cfg = getattr(getattr(config.agent_runner, "_transport", None), "_config", None)
        _transport_model = getattr(_transport_cfg, "model", None)
        self._model_id = _transport_model or config.cfg.execution.effective_model()

        # Set during run() / resume() — not constructor state.
        self._run_id: str = ""
        self._shared_memory: ShortTermMemory | None = None

    # ── public entry points ───────────────────────────────────────────────────

    async def run(self, intent: str) -> WorkflowContext:
        """Start a fresh workflow run for the given intent.

        Returns the populated ``WorkflowContext`` so that subclasses can call
        ``ctx = await super().run(intent)`` and continue with additional phases
        (PRD-114 composite workflow pattern).
        """
        from agenthicc.workflows.plugin import WorkflowContext, WorkflowRun
        from lauren_ai._memory import ShortTermMemory
        from agenthicc.kernel import Event

        self._shared_memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        handle = self._cfg.workflow_handle
        run_id = handle.run_id if handle is not None else uuid.uuid4().hex
        self._run_id = run_id

        context = WorkflowContext(intent=intent, run_id=run_id, workflow_name=self._plugin.name)
        first_phase = self._plugin.first_phase()
        if handle is not None:
            handle.attach_context(context)
            if first_phase is not None:
                handle.update_phase(first_phase.name, 0, 0)
        wf_run = WorkflowRun(
            run_id=run_id,
            workflow_name=self._plugin.name,
            intent=intent,
            current_phase=first_phase.name if first_phase is not None else None,
            total_phases=len(self._plugin.phases),
        )
        self._cfg.app_state.workflow_run.set(wf_run)

        await self._cfg.processor.emit(
            Event.create(
                "WorkflowRunStarted",
                {
                    "run_id": run_id,
                    "workflow_name": self._plugin.name,
                    "intent": intent,
                    "phase_names": self._plugin.phase_names(),
                },
            )
        )

        start_phase = first_phase.name if first_phase is not None else None
        await self._run_phase_loop(intent, context, wf_run, run_id, start_phase)
        handle = self._cfg.workflow_handle
        if handle is not None:
            live_run = self._cfg.app_state.workflow_run()
            if live_run is not None and live_run.status == "complete":
                handle.mark_terminal("complete")
                if handle.checkpoint_supported:
                    handle.save_checkpoint(reason="complete")
        return context

    async def resume(self, context: object) -> None:
        """Resume a workflow from a pre-populated WorkflowContext.

        Phases already present in ``context.phase_outputs`` are skipped;
        execution continues from the first incomplete phase.
        """
        from agenthicc.workflows.plugin import WorkflowContext, WorkflowRun, PhaseRunRecord
        from lauren_ai._memory import ShortTermMemory

        if not isinstance(context, WorkflowContext):
            raise TypeError("workflow resume requires a WorkflowContext")

        run_id = context.run_id
        self._run_id = run_id
        self._shared_memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        handle = self._cfg.workflow_handle
        if handle is not None:
            handle.attach_context(context)

        phase_history = [
            PhaseRunRecord(
                phase_name=name,
                role=output.role,
                approved=output.approved,
                output_summary=output.full_text[:200],
                iteration=1,
                duration_s=output.duration_s,
            )
            for name, output in context.phase_outputs.items()
        ]
        wf_run = WorkflowRun(
            run_id=run_id,
            workflow_name=self._plugin.name,
            intent=context.intent,
            current_phase=None,
            total_phases=len(self._plugin.phases),
            phase_history=phase_history,
        )
        self._cfg.app_state.workflow_run.set(wf_run)

        start_phase = self._find_resume_phase(context)
        if start_phase is None:
            wf_run = dataclasses.replace(wf_run, status="complete", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            if handle is not None:
                handle.mark_terminal("complete")
                handle.save_checkpoint(reason="complete")
            return

        try:
            await self._run_phase_loop(context.intent, context, wf_run, run_id, start_phase)
        except (asyncio.CancelledError, KeyboardInterrupt):
            if handle is not None and handle.is_pause_requested():
                handle.attach_context(context)
            raise
        if handle is not None:
            live_run = self._cfg.app_state.workflow_run()
            status = live_run.status if live_run is not None else "failed"
            if status == "complete":
                handle.mark_terminal("complete")
            if status == "complete" and handle.checkpoint_supported:
                handle.save_checkpoint(reason=status)

    # ── phase loop ────────────────────────────────────────────────────────────

    async def _run_phase_loop(
        self,
        intent: str,
        context: WorkflowContext,
        wf_run: WorkflowRun,
        run_id: str,
        start_phase: str | None,
    ) -> None:
        from agenthicc.workflows.plugin import PhaseRunRecord
        from agenthicc.kernel import Event

        iteration_counts: dict[str, int] = dict(context.phase_iterations)
        _processed_parallel: set[str] = set()
        phase_name = start_phase

        try:
            while phase_name is not None:
                spec = self._plugin.get_phase(phase_name)
                if spec is None:
                    log.error("Workflow %s: unknown phase %r", self._plugin.name, phase_name)
                    wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
                    self._cfg.app_state.workflow_run.set(wf_run)
                    return

                if phase_name in _processed_parallel:
                    phase_name = spec.next
                    continue

                handle = self._cfg.workflow_handle
                continuing = handle is not None and handle.is_resuming_phase(phase_name)
                count = iteration_counts.get(phase_name, 0)
                if not continuing and spec.max_iterations != -1 and count >= spec.max_iterations:
                    log.warning(
                        "Workflow %s: phase %r hit max_iterations=%d",
                        self._plugin.name,
                        phase_name,
                        spec.max_iterations,
                    )
                    wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
                    self._cfg.app_state.workflow_run.set(wf_run)
                    self._cfg.conv_store.append_event(
                        "error",
                        {
                            "message": (
                                f"Workflow '{self._plugin.name}': phase '{phase_name}' exceeded "
                                f"max_iterations={spec.max_iterations}. Stopping."
                            )
                        },
                    )
                    return
                iteration_counts[phase_name] = count if continuing else count + 1

                # Opt-in global cap — only enforced when max_total_phase_runs > 0.
                # Default is 0 (unlimited) so the execute↔review loop can iterate freely.
                _max_total = self._plugin.max_total_phase_runs
                if _max_total > 0:
                    _total_runs = sum(iteration_counts.values())
                    if _total_runs >= _max_total:
                        log.warning(
                            "Workflow %s: global cap reached (%d/%d phase runs). Stopping.",
                            self._plugin.name,
                            _total_runs,
                            _max_total,
                        )
                        wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
                        self._cfg.app_state.workflow_run.set(wf_run)
                        self._cfg.conv_store.append_event(
                            "error",
                            {
                                "message": (
                                    f"Workflow '{self._plugin.name}' stopped after {_total_runs} phase "
                                    f"runs (limit: {_max_total}). Use /auto to continue manually."
                                )
                            },
                        )
                        return

                phase_idx = next(
                    (i for i, p in enumerate(self._plugin.phases) if p.name == phase_name), 0
                )
                wf_run = dataclasses.replace(
                    wf_run,
                    current_phase=phase_name,
                    current_phase_index=phase_idx,
                )
                self._cfg.app_state.workflow_run.set(wf_run)
                context.current_phase = phase_name
                context.phase_iteration = iteration_counts[phase_name]
                context.phase_iterations[phase_name] = context.phase_iteration
                context.next_phase = None
                if handle is not None:
                    handle.attach_context(context)
                    handle.update_phase(phase_name, phase_idx, context.phase_iteration)

                if spec.parallel_with:
                    peer_specs = [spec]
                    for peer_name in spec.parallel_with:
                        peer_spec = self._plugin.get_phase(peer_name)
                        if peer_spec is not None:
                            peer_specs.append(peer_spec)
                    from agenthicc.runners.workflow_phase_subagents import (
                        bind_shared_parallel_memory,
                    )

                    with bind_shared_parallel_memory():
                        outputs = await asyncio.gather(
                            *[self._run_phase(ps, intent, context) for ps in peer_specs],
                        )
                    parallel_gate_error: str | None = None
                    for ps, output in zip(peer_specs, outputs, strict=True):
                        gate_error = self._command_gate_error(ps, output)
                        if gate_error is not None:
                            parallel_gate_error = gate_error
                            output = dataclasses.replace(
                                output,
                                approved=False,
                                metadata={
                                    **output.metadata,
                                    "command_gate_error": gate_error,
                                },
                            )
                        context.add_output(output)
                        record = PhaseRunRecord(
                            phase_name=ps.name,
                            role=ps.agent_type,
                            approved=output.approved,
                            output_summary=output.full_text[:200],
                            iteration=iteration_counts.get(ps.name, 1),
                            duration_s=output.duration_s,
                        )
                        wf_run = dataclasses.replace(
                            wf_run,
                            phase_history=wf_run.phase_history + [record],
                        )
                    _processed_parallel.update(ps.name for ps in peer_specs)
                    if parallel_gate_error is not None:
                        wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
                        self._cfg.app_state.workflow_run.set(wf_run)
                        return
                    phase_name = spec.next
                    context.next_phase = phase_name
                    if handle is not None:
                        handle.attach_context(context)
                        handle.persist_checkpoint(reason="phase_transition")
                    continue

                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseStarted",
                        {
                            "run_id": run_id,
                            "phase_name": phase_name,
                            "workflow_name": self._plugin.name,
                        },
                    )
                )

                output = await self._run_phase(spec, intent, context)
                command_gate_error = self._command_gate_error(spec, output)
                if command_gate_error is not None:
                    output = dataclasses.replace(
                        output,
                        approved=False,
                        metadata={
                            **output.metadata,
                            "command_gate_error": command_gate_error,
                        },
                    )
                if handle is not None and self._cfg.phase_subagents is not None:
                    output = dataclasses.replace(
                        output,
                        metadata={**output.metadata, "phase_invocation": handle.phase_invocation},
                    )
                context.add_output(output)

                record = PhaseRunRecord(
                    phase_name=spec.name,
                    role=spec.agent_type,
                    approved=output.approved,
                    output_summary=output.full_text[:200],
                    iteration=context.phase_iteration,
                    duration_s=output.duration_s,
                )
                wf_run = dataclasses.replace(
                    wf_run,
                    phase_history=wf_run.phase_history + [record],
                )
                self._cfg.app_state.workflow_run.set(wf_run)

                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseCompleted",
                        {
                            "run_id": run_id,
                            "phase_name": phase_name,
                            "role": spec.agent_type,
                            "full_text": output.full_text,
                            "approved": output.approved,
                            "structured": output.structured or {},
                            "metadata": output.metadata,
                        },
                    )
                )

                phase_name = self._determine_transition(spec, output)
                context.next_phase = phase_name
                if handle is not None:
                    # Persist the output and selected graph edge before the
                    # next phase is entered. A crash here resumes the chosen
                    # edge rather than replaying or guessing.
                    handle.attach_context(context)
                    handle.persist_checkpoint(reason="phase_transition")
                if command_gate_error is not None:
                    wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
                    self._cfg.app_state.workflow_run.set(wf_run)
                    await self._cfg.processor.emit(
                        Event.create(
                            "WorkflowRunCompleted",
                            {
                                "run_id": run_id,
                                "workflow_name": self._plugin.name,
                                "phases_run": len(wf_run.phase_history),
                                "status": "failed",
                                "error": command_gate_error,
                            },
                        )
                    )
                    return

            wf_run = dataclasses.replace(wf_run, status="complete", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            await self._cfg.processor.emit(
                Event.create(
                    "WorkflowRunCompleted",
                    {
                        "run_id": run_id,
                        "workflow_name": self._plugin.name,
                        "phases_run": len(wf_run.phase_history),
                        "status": "complete",
                    },
                )
            )

        except (asyncio.CancelledError, KeyboardInterrupt):
            handle = self._cfg.workflow_handle
            if handle is not None and handle.is_pause_requested():
                wf_run = dataclasses.replace(wf_run, status="paused")
            else:
                wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            raise
        except Exception as exc:
            log.error("WorkflowRunner error: %s", exc, exc_info=True)
            wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            # A failed agent turn has already published its own redacted,
            # classified error (TUX-08); repeating it here would persist the
            # provider's exception text.
            if reported_failure(exc) is None:
                self._cfg.conv_store.append_event(
                    "error", {"message": f"Workflow '{self._plugin.name}' failed: {exc}"}
                )
            # The session owner is the single failure boundary. Re-raising
            # preserves the original exception category and lets it checkpoint
            # the already-attached typed context instead of treating this as a
            # normal completed runner return.
            raise

    # ── resume helpers ────────────────────────────────────────────────────────

    def _find_resume_phase(self, context: WorkflowContext) -> str | None:
        """Walk the phase-transition graph to find the first incomplete phase."""
        if context.next_phase is not None and self._plugin.get_phase(context.next_phase):
            return context.next_phase
        if context.current_phase is not None and self._plugin.get_phase(context.current_phase):
            output = context.phase_outputs.get(context.current_phase)
            if output is None:
                return context.current_phase
            handle = self._cfg.workflow_handle
            if (
                self._cfg.phase_subagents is not None
                and handle is not None
                and handle.phase_invocation
                and handle.is_resuming_phase(context.current_phase)
                and output.metadata.get("phase_invocation") != handle.phase_invocation
            ):
                return context.current_phase
        completed = set(context.phase_outputs.keys())
        first_phase = self._plugin.first_phase()
        phase_name = first_phase.name if first_phase is not None else None
        seen: set[str] = set()

        while phase_name is not None:
            if phase_name in seen:
                break
            seen.add(phase_name)
            if phase_name not in completed:
                return phase_name
            spec = self._plugin.get_phase(phase_name)
            if spec is None:
                return None
            output = context.phase_outputs[phase_name]
            phase_name = self._determine_transition(spec, output)

        return None

    # ── phase execution ───────────────────────────────────────────────────────

    async def _run_phase_turn(
        self,
        spec: "PhaseSpec",
        text: str,
        options: "AgentTurnOptions",
    ) -> None:
        """Run one phase turn with its declared terminal wait policy."""

        from agenthicc.background.terminals import (
            reset_current_terminal_wait_policy,
            set_current_terminal_wait_policy,
        )

        token = set_current_terminal_wait_policy(spec.terminal_wait_policy)
        try:
            from agenthicc.runners.agent_turn import _run_agent_turn
            from agenthicc.runners.workflow_phase_subagents import run_phase_turn

            async def run_turn(message: str, wake_key: str | None) -> None:
                await _run_agent_turn(message, **options, subagent_wake_key=wake_key)

            await run_phase_turn(
                self._cfg,
                spec.name,
                options["session_memory"],
                options["extra_tools"] or (),
                run_turn,
                text,
            )
        finally:
            reset_current_terminal_wait_policy(token)

    async def _run_phase(
        self, spec: PhaseSpec, intent: str, context: WorkflowContext
    ) -> PhaseOutput:
        """Execute one declarative phase and assemble its prompt contract.

        Prompt precedence is deliberately explicit:

        1. A non-empty ``spec.system_prompt_override`` replaces the selected
           ``AgentsRegistry`` role prompt.
        2. An empty override falls back to
           ``agents_registry.get_role_system_prompt(spec.agent_type)``.
        3. The runner appends framework-owned requirements-clarification and
           phase-transition instructions to that phase prompt.

        The result is passed as ``phase_prompt`` to
        ``build_workflow_prompt_contract``. For contract-native turns, the
        immutable base/cache policy remains in the provider system message and
        this phase prompt is rendered as dynamic append-only context. This
        keeps phase changes, artifacts, and transition instructions out of the
        stable cache prefix. The phase's ``phase_text`` is the current-turn
        task/context and is separate from the phase prompt.

        This method is only the execution source for plugins using the generic
        runner. Specialized runners such as ``CodePlanRunner`` implement their
        own phase methods and use explicit ``system_prompt=`` arguments instead
        of reading ``PhaseSpec.system_prompt_override``. Human phases return
        through the human-interaction path before any agent prompt is built, so
        the override has no effect for ``agent_type="human"``.
        """
        from agenthicc.workflows.plugin import (
            PhaseOutput,
            _parse_output_schema,
            _WORKFLOW_USER_QUESTION_REMINDER,
            phase_transition_instruction,
        )
        from agenthicc.runners.prompt_contract import (
            build_workflow_prompt_contract,
        )

        if spec.agent_type == "human":
            return await self._run_human_phase(spec, context)

        phase_text = self._build_phase_prompt(spec, intent, context)
        tool_surface_generation = self._cfg.tool_surface.current().generation
        filtered = self._filter_tools(spec)
        # Generic-runner precedence: the declarative phase override wins over
        # the role registry prompt, but it is only the phase-specific seed.
        # Framework policy and transition instructions are appended below.
        role_prompt = (
            spec.system_prompt_override
            or self._cfg.agents_registry.get_role_system_prompt(spec.agent_type)
        )
        output_buf: list[str] = []
        t0 = time.monotonic()
        command_outcomes: list[dict[str, object]] = []

        plan_event: asyncio.Event | None = None
        plan_data: dict[str, object] = {}
        execute_event: asyncio.Event | None = None
        execute_data: dict[str, object] = {}
        review_event: asyncio.Event | None = None
        review_data: dict[str, object] = {}
        if self._cfg.approval_svc is not None:
            from agenthicc.workflows.code_plan.phase_tools import (
                make_planner_tools,
                make_executor_tools,
                make_reviewer_tools,
            )

            plan_event = asyncio.Event()
            filtered.extend(
                make_planner_tools(
                    self._cfg.approval_svc,
                    plan_event,
                    plan_data,
                )
            )
            execute_event = asyncio.Event()
            filtered.extend(make_executor_tools(execute_event, execute_data))
            if spec.require_explicit_review:
                review_event = asyncio.Event()
                filtered.extend(make_reviewer_tools(review_event, review_data))

        expected_transition_tools: tuple[str, ...]
        if spec.require_plan_finalization:
            expected_transition_tools = ("request_plan_approval", "finalize_plan")
        elif spec.require_explicit_completion:
            expected_transition_tools = ("mark_execute_complete",)
        elif spec.require_explicit_review:
            expected_transition_tools = ("approve_review", "reject_review")
        else:
            expected_transition_tools = ()
        # Keep framework-owned instructions outside the user-authored override
        # itself. They apply to every declarative phase and ensure that asking
        # questions and changing phases remain tool-controlled.
        role_prompt = (
            f"{role_prompt}\n\n"
            f"{_WORKFLOW_USER_QUESTION_REMINDER}\n\n"
            f"{phase_transition_instruction(filtered, phase_name=spec.name, expected_tool_names=expected_transition_tools)}"
        ).strip()

        _original_mode = self._cfg.app_state.active_mode()
        if spec.mode_override and self._mode_manager is not None:
            # Workflow declarations are a configuration boundary.  An unknown
            # or internal-only mode must not silently run under the caller's
            # current policy; resolve first so the error includes canonical
            # choices and aliases are migrated to their canonical identity.
            override_name = self._mode_manager.resolve_name(spec.mode_override)
            self._mode_manager.set_by_name(override_name)

        # PRD-111: per-phase model override from WorkflowParams.
        # Empty model_for_phase() falls back to the global model_id.
        import dataclasses as _dataclasses

        _phase_model = (
            self._cfg.params.model_for_phase(spec.name, self._model_id)
            if self._cfg.params is not None
            else self._model_id
        )
        _base_exec = self._cfg.cfg.execution
        _exec_cfg = (
            _dataclasses.replace(_base_exec, model=_phase_model)
            if _phase_model != getattr(_base_exec, "model", _phase_model)
            and _dataclasses.is_dataclass(_base_exec)
            else _base_exec
        )

        # Declarative phases may expose different capability-filtered tools.
        # Keep the stable region empty here rather than accidentally treating a
        # phase-specific read/write tool as reusable across the whole workflow;
        # every visible tool remains deterministic in the phase-local region.
        # ``phase_prompt`` is dynamic by design. The stable workflow/cache
        # policy is supplied by build_workflow_prompt_contract(); do not move
        # this phase-specific text into a custom stable prefix.
        prompt_contract = build_workflow_prompt_contract(
            workflow_name=self._plugin.name,
            phase_prompt=role_prompt,
            stable_tools=(),
            phase_tools=filtered,
            execution=_exec_cfg,
        )
        record_contract = getattr(self._cfg.workflow_handle, "record_prompt_contract", None)
        if callable(record_contract):
            record_contract(prompt_contract)

        # Shared kwargs for all _run_agent_turn calls in this phase.
        _turn_kwargs: AgentTurnOptions = {
            "runner": self._cfg.agent_runner,
            "processor": self._cfg.processor,
            "session_memory": self._shared_memory,
            "conversation_id": self._cfg.conversation_id,
            "max_agent_turns": spec.max_turns,
            "conv_store": self._cfg.conv_store,
            "app_state": self._cfg.app_state,
            "exec_cfg": _exec_cfg,
            "skills": self._cfg.skills,
            "skill_permissions": self._cfg.cfg.agents.skill_permissions_for(spec.agent_type),
            "mention_cache": self._cfg.mention_cache,
            "extra_tools": filtered,
            "tool_surface_generation": tool_surface_generation,
            "mcp_registry": self._cfg.mcp_registry,
            "active_agent": spec.agent_type,
            "completed_turns": self._cfg.completed_turns,
            "approval_svc": self._cfg.approval_svc,
            "workspace_access": self._cfg.workspace_access,
            "output_collector": output_buf,
            "command_outcomes": command_outcomes,
            "next_queued_message": self._cfg.next_queued_message,
            "live_effort": self._cfg.live_effort,
            "usage_ledger": self._cfg.usage_ledger,
            "browser_manager": self._cfg.browser_manager,
            "subagent_registry": self._cfg.subagent_registry,
            "agent_config": self._cfg.cfg,
            "instructions": self._cfg.cfg.instructions,
            "agents_registry": self._cfg.agents_registry,
            "system_prompt_suffix": role_prompt,
            "prompt_contract": prompt_contract,
        }

        try:
            if spec.require_explicit_completion and execute_event is not None:
                # Continuation loop — one agent, many turns, until the completion
                # tool fires.  The shared ShortTermMemory carries full context so
                # each continuation is a genuine resume, not a restart.
                max_cont = spec.max_iterations if spec.max_iterations > 0 else 10
                for attempt in range(1, max_cont + 1):
                    text = (
                        phase_text
                        if attempt == 1
                        else (
                            "Continue implementing — you have not yet called "
                            "mark_execute_complete(). Resume from where you left off "
                            "and complete all remaining tasks. Call "
                            "mark_execute_complete() once everything is done."
                        )
                    )
                    try:
                        await self._run_phase_turn(spec, text, _turn_kwargs)
                    except (asyncio.CancelledError, KeyboardInterrupt):
                        raise
                    except Exception as exc:
                        log.error(
                            "Phase %r continuation %d error: %s",
                            spec.name,
                            attempt,
                            exc,
                        )
                        # A provider/tool/phase exception is not a rejected
                        # phase. Let the session owner checkpoint the typed
                        # cursor; turning it into a synthetic output could
                        # route to on_reject or accidentally complete the run.
                        raise
                    if execute_event.is_set():
                        break

            elif spec.require_explicit_review and review_event is not None:
                # Continuation loop — loops until approve_review() or reject_review()
                # is called.  If the agent ends its turn without calling either tool,
                # a reminder prompt is sent so it gets another attempt.
                max_cont = spec.max_iterations if spec.max_iterations > 0 else 10
                for attempt in range(1, max_cont + 1):
                    text = (
                        phase_text
                        if attempt == 1
                        else (
                            "You have not yet called approve_review() or reject_review(). "
                            "Review the implementation now and call one of these tools: "
                            "approve_review(summary) if all tests pass and the code is correct, "
                            "or reject_review(reason) if there are issues that need fixing."
                        )
                    )
                    try:
                        await self._run_phase_turn(spec, text, _turn_kwargs)
                    except (asyncio.CancelledError, KeyboardInterrupt):
                        raise
                    except Exception as exc:
                        log.error(
                            "Phase %r continuation %d error: %s",
                            spec.name,
                            attempt,
                            exc,
                        )
                        raise
                    if review_event.is_set():
                        break

            elif spec.require_plan_finalization and plan_event is not None:
                # Continuation loop — loops until finalize_plan() is called.
                # If the agent ends its turn without calling finalize_plan(),
                # a reminder prompt is sent that re-states the user's task so
                # the agent stays focused on producing and approving the plan.
                max_cont = spec.max_iterations if spec.max_iterations > 0 else 10
                for attempt in range(1, max_cont + 1):
                    text = (
                        phase_text
                        if attempt == 1
                        else (
                            "You have not yet finalized the plan. "
                            "Return to the task described above, develop or refine your "
                            "implementation plan, present it with request_plan_approval(plan), "
                            "and once it is approved call finalize_plan(plan)."
                        )
                    )
                    try:
                        await self._run_phase_turn(spec, text, _turn_kwargs)
                    except (asyncio.CancelledError, KeyboardInterrupt):
                        raise
                    except Exception as exc:
                        log.error(
                            "Phase %r continuation %d error: %s",
                            spec.name,
                            attempt,
                            exc,
                        )
                        raise
                    if plan_event.is_set():
                        break

            else:
                await self._run_phase_turn(spec, phase_text, _turn_kwargs)
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except Exception as exc:
            log.error("Phase %r agent error: %s", spec.name, exc)
            # Do not encode an exception as an ordinary rejected output. The
            # owner must see the original exception so its typed context is
            # persisted as an error-paused checkpoint at this phase.
            raise
        finally:
            if spec.mode_override and self._mode_manager is not None:
                self._mode_manager.restore(_original_mode)

        # Phase-specific flags are checked first — they must take priority over
        # the generic event-presence checks below, because plan_event / execute_event
        # are injected into EVERY phase and would otherwise short-circuit all others.
        if spec.require_explicit_review and review_event is not None:
            if review_event.is_set():
                action = review_data.get("action", "reject")
                if action == "approve":
                    return PhaseOutput(
                        phase_name=spec.name,
                        role=spec.agent_type,
                        full_text=_text_value(review_data.get("summary"), "".join(output_buf)),
                        approved=True,
                        metadata={"command_outcomes": list(command_outcomes)}
                        if command_outcomes
                        else {},
                        agent_id=uuid.uuid4().hex[:8],
                        duration_s=time.monotonic() - t0,
                    )
                else:
                    return PhaseOutput(
                        phase_name=spec.name,
                        role=spec.agent_type,
                        full_text=_text_value(review_data.get("reason"), "".join(output_buf)),
                        approved=False,
                        metadata={"command_outcomes": list(command_outcomes)}
                        if command_outcomes
                        else {},
                        agent_id=uuid.uuid4().hex[:8],
                        duration_s=time.monotonic() - t0,
                    )
            else:
                # Agent didn't call either review tool — retry the review phase.
                return PhaseOutput(
                    phase_name=spec.name,
                    role=spec.agent_type,
                    full_text="".join(output_buf),
                    approved=False,
                    metadata={
                        "__next_phase__": spec.name,
                        "command_outcomes": list(command_outcomes),
                    },
                    agent_id=uuid.uuid4().hex[:8],
                    duration_s=time.monotonic() - t0,
                )

        elif spec.require_plan_finalization and plan_event is not None:
            if plan_event.is_set() and "plan" in plan_data:
                full_text = _text_value(plan_data.get("plan"), "".join(output_buf))
            else:
                return PhaseOutput(
                    phase_name=spec.name,
                    role=spec.agent_type,
                    full_text="".join(output_buf),
                    approved=False,
                    metadata={"command_outcomes": list(command_outcomes)}
                    if command_outcomes
                    else {},
                    agent_id=uuid.uuid4().hex[:8],
                    duration_s=time.monotonic() - t0,
                )

        elif spec.require_explicit_completion and execute_event is not None:
            if execute_event.is_set():
                full_text = _text_value(execute_data.get("summary"), "".join(output_buf))
            else:
                return PhaseOutput(
                    phase_name=spec.name,
                    role=spec.agent_type,
                    full_text="".join(output_buf),
                    approved=False,
                    metadata={"command_outcomes": list(command_outcomes)}
                    if command_outcomes
                    else {},
                    agent_id=uuid.uuid4().hex[:8],
                    duration_s=time.monotonic() - t0,
                )

        else:
            full_text = "".join(output_buf)

        structured = _parse_output_schema(full_text, spec.output_schema)

        # Review phase: if <review> tag missing the turn ended without a decision —
        # retry the review phase itself rather than routing back through execute.
        if structured and structured.get("incomplete"):
            return PhaseOutput(
                phase_name=spec.name,
                role=spec.agent_type,
                full_text=full_text,
                approved=False,
                metadata={
                    "__next_phase__": spec.name,
                    "command_outcomes": list(command_outcomes),
                },  # retry same phase
                agent_id=uuid.uuid4().hex[:8],
                duration_s=time.monotonic() - t0,
            )

        approved: bool | None = None
        if structured and "approved" in structured:
            approved = bool(structured["approved"]) if structured["approved"] is not None else None

        return PhaseOutput(
            phase_name=spec.name,
            role=spec.agent_type,
            full_text=full_text,
            structured=structured,
            approved=approved,
            metadata={"command_outcomes": list(command_outcomes)} if command_outcomes else {},
            agent_id=uuid.uuid4().hex[:8],
            duration_s=time.monotonic() - t0,
        )

    async def _run_human_phase(self, spec: PhaseSpec, context: WorkflowContext) -> PhaseOutput:
        from agenthicc.workflows.plugin import PhaseOutput

        if self._cfg.approval_svc is None:
            log.warning("Human phase %r in headless mode — auto-approving", spec.name)
            return PhaseOutput(
                phase_name=spec.name,
                role="human",
                full_text="[auto-approved: no approval service]",
                approved=True,
                agent_id="headless",
            )

        prior_text = ""
        if context.phase_outputs:
            last_name = list(context.phase_outputs)[-1]
            last_output = context.phase_outputs[last_name]
            prior_text = last_output.full_text[:2000]

        import asyncio as _asyncio
        from agenthicc.tools.approval import ApprovalRequest

        req = ApprovalRequest(
            tool_name=f"Review: {spec.name}",
            tool_use_id=uuid.uuid4().hex,
            tool_input={"plan": prior_text} if prior_text else {},
            capabilities=frozenset(),
            event=_asyncio.Event(),
            kind="plan_review",
        )
        response = await self._cfg.approval_svc.request_approval(req)
        full_text = response.message if response.message else "[human review]"

        return PhaseOutput(
            phase_name=spec.name,
            role="human",
            full_text=full_text,
            approved=response.allowed,
            agent_id="human",
        )

    @staticmethod
    def _command_gate_error(spec: "PhaseSpec", output: "PhaseOutput") -> str | None:
        """Return a transition-blocking error for declared command requirements."""

        if not (spec.require_successful_commands or spec.require_readiness):
            return None
        raw = output.metadata.get("command_outcomes", [])
        outcomes = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
        latest: dict[str, dict[str, object]] = {}
        for item in outcomes:
            terminal_id = item.get("terminal_id")
            if isinstance(terminal_id, str):
                latest[terminal_id] = item
        considered = list(latest.values()) or outcomes
        if spec.require_successful_commands:
            failures = [
                item
                for item in considered
                if item.get("state") not in {"exited"}
                or item.get("ok") is not True
                or item.get("returncode") not in {0, None}
            ]
            if failures:
                state = str(failures[-1].get("state", "failed"))
                reason = str(
                    failures[-1].get("termination_reason") or failures[-1].get("stderr") or state
                ).strip()
                return f"required command did not succeed ({state}): {reason[:400]}"
        if spec.require_readiness:
            ready = [item for item in considered if item.get("ready") is True]
            if not ready:
                state = (
                    str(considered[-1].get("state", "not_started")) if considered else "not_started"
                )
                return f"required service readiness was not established ({state})"
        return None

    # ── helpers ───────────────────────────────────────────────────────────────

    def _filter_tools(self, spec: PhaseSpec) -> list[ToolLike]:
        """Return the project tools *spec*'s phase may use under its own mode.

        The tools are filtered before the phase switches to
        ``spec.mode_override``, so the override is resolved here rather than
        filtering by the caller's mode.
        """
        from agenthicc.tools.capabilities import get_tool_capabilities
        from agenthicc.tui.runtime.mode_manager import phase_mode

        mode_blocked = phase_mode(
            self._cfg.app_state.active_mode(), self._mode_manager, spec.mode_override
        ).blocked_capabilities
        phase_allowed = spec.resolved_allowed_caps

        all_tools: list[ToolLike] = list(self._cfg.extension_tools())
        if self._cfg.mcp_registry is not None:
            try:
                all_tools += self._cfg.mcp_registry.all_tools()
            except Exception:  # noqa: BLE001
                pass

        result: list[ToolLike] = []
        for tool in all_tools:
            caps = get_tool_capabilities(tool)
            if caps & mode_blocked:
                continue
            if phase_allowed is not None and not (caps <= phase_allowed):
                continue
            result.append(tool)
        # Reuse the existing interactive question tool in every generic
        # workflow phase. It remains safe in headless runs, where the factory
        # returns a cancelled result, and mode policy still gates CONTROL.
        from agenthicc.tools.capabilities import ToolCapability

        if ToolCapability.CONTROL not in mode_blocked:
            from agenthicc.workflows.code_plan.phase_tools import make_questions_tool

            result.extend(make_questions_tool(self._cfg.approval_svc))
        return result

    def _determine_transition(self, spec: PhaseSpec, output: PhaseOutput) -> str | None:
        if output.metadata and "__next_phase__" in output.metadata:
            next_phase = output.metadata["__next_phase__"]
            return next_phase if isinstance(next_phase, str) else None
        if output.approved is False and spec.on_reject:
            return spec.on_reject
        return spec.next

    def _build_phase_prompt(self, spec: PhaseSpec, intent: str, context: WorkflowContext) -> str:
        ctx_block = context.as_system_block()
        return f"{ctx_block}\n\nTask: {intent}"


# build_workflow_runner() removed in PRD-116 — use plugin_cls.build_runner() instead.
