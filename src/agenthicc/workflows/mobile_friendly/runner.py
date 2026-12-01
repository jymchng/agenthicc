"""Runner of the ``mobile_friendly`` workflow: an evidence-led mobile audit and enhancement."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING

from agenthicc.workflows.base_runner import BaseWorkflowRunner
from agenthicc.workflows.code_plan.runner import CodePlanRunner
from agenthicc.workflows.mobile_friendly.definition import (
    MobileFriendlyParams,
    MobileFriendlyWorkflow,
    phase_pairs,
)
from agenthicc.workflows.mobile_friendly.prompts import CACHE_CONTRACT, PROMPTS
from agenthicc.workflows.mobile_friendly.state import (
    AUDIT_EXCLUDED,
    PHASES,
    MobileContext,
    MobileState,
    active_phases,
)
from agenthicc.workflows.phase_lifecycle import (
    PhaseAnnotation,
    checkpoint_phase_boundary,
    publish_phase_annotation,
    reconcile_phase_cursor,
)
from agenthicc.workflows.phase_transition import record_phase_transition

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

    from agenthicc.tools.base import ToolLike
    from agenthicc.tui.runtime.mode_manager import ModeManager
    from agenthicc.workflows.config import WorkflowConfig

__all__ = ["MAX_ATTEMPTS", "MobileFriendlyRunner"]

#: Model turns a phase may spend without calling a transition tool before the run fails.
MAX_ATTEMPTS = 3

_AUDIT_EXCLUDED_STATES = frozenset(MobileState[name.upper()] for name in AUDIT_EXCLUDED)

#: The phase after each phase that has exactly one way forward.
_NEXT = {
    "reconnaissance": MobileState.APPLICATION_INTERROGATION,
    "application_interrogation": MobileState.FINDINGS_PRESERVATION,
    "findings_preservation": MobileState.GAP_ANALYSIS,
    "gap_analysis": MobileState.ENHANCEMENT_PROPOSAL,
    "enhancement_proposal": MobileState.DESIGN_RESEARCH,
    "design_research": MobileState.MOBILE_ARCHITECTURE,
    "mobile_architecture": MobileState.IMPLEMENTATION_PLAN,
    "implementation": MobileState.RESPONSIVE_TESTING,
    "responsive_testing": MobileState.REFINEMENT_VERIFICATION,
    "final_report": MobileState.COMPLETE,
}


def _transition_tools(
    event: asyncio.Event,
    data: dict[str, object],
    pairs: tuple[tuple[str, str], ...],
) -> list[ToolLike]:
    """One fixed-outcome transition tool per pair. The provider schema carries only a summary."""
    from lauren_ai._tools import tool

    from agenthicc.tools.capabilities import tool_control

    def make_tool(tool_name: str, fixed_outcome: str) -> ToolLike:
        @tool_control
        @tool(
            name=tool_name,
            description=(
                f"End the phase with the outcome {fixed_outcome!r}; summary is what the "
                "phase established, in your own words."
            ),
        )
        async def transition(summary: str) -> dict[str, object]:
            """End the current phase with a fixed outcome and a summary of what it established."""
            return record_phase_transition(event, data, outcome=fixed_outcome, summary=summary)

        return transition

    return [make_tool(name, outcome) for name, outcome in pairs]


class MobileFriendlyRunner(BaseWorkflowRunner):
    """Drives the phases with its own state machine and CodePlan's turn boundary."""

    workflow_name = "mobile_friendly"
    total_phases = len(PHASES)

    def __init__(self, config: WorkflowConfig, mode_manager: ModeManager | None = None) -> None:
        self._cfg = config
        self._phase_executor = CodePlanRunner(config, mode_manager)
        self._model_id: str = self._phase_executor._model_id

    @staticmethod
    def _active(ctx: MobileContext) -> tuple[str, ...]:
        return active_phases(ctx.selected_phase_names, ctx.audit_only)

    def _publish(self, ctx: MobileContext, name: str) -> None:
        names = self._active(ctx)
        ctx.phase_attempts[name] = ctx.phase_attempts.get(name, 0) + 1
        publish_phase_annotation(
            self._cfg,
            PhaseAnnotation(
                workflow_name=self.workflow_name,
                phase_name=name,
                phase_index=names.index(name),
                total_phases=len(names),
                run_id=ctx.run_id,
                intent=ctx.intent,
                model_id=self._model_id,
                phase_iteration=ctx.phase_iteration,
                phase_attempt=ctx.phase_attempts[name],
                plan_version=ctx.plan_version,
            ),
            ctx,
        )

    def _boundary(
        self, ctx: MobileContext, completed: str, next_name: str | None, outcome: str
    ) -> None:
        names = self._active(ctx)
        index = names.index(next_name) if next_name in names else names.index(completed)
        checkpoint_phase_boundary(
            self._cfg,
            ctx,
            completed_phase=completed,
            next_phase=next_name,
            phase_index=index,
            phase_iteration=ctx.phase_iteration,
            outcome=outcome,
        )

    async def _invoke(
        self, ctx: MobileContext, name: str, memory: ShortTermMemory
    ) -> tuple[str, str]:
        """Run *name* until the model calls one of its transition tools."""
        max_turns = next(p.max_turns for p in MobileFriendlyWorkflow.phases if p.name == name)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._publish(ctx, name)
            event = asyncio.Event()
            data: dict[str, object] = {}
            available = ", ".join(f"{tool}(summary)" for tool, _ in phase_pairs(name))
            dynamic = (
                f"Intent: {ctx.intent}\nScope: {ctx.scope}\n"
                f"Audit only: {ctx.audit_only}\nPrior artifacts: {ctx.artifacts}\n"
                f"Phase: {name}; attempt {attempt}/{MAX_ATTEMPTS}.\n"
                f"{PROMPTS[name]}\nAvailable transition tool(s): {available}. "
                "Only a successful transition-tool call changes phase; prose never advances."
            )
            await self._phase_executor.run_phase(
                intent=ctx.intent,
                text=dynamic,
                stable_system_prompt=CACHE_CONTRACT,
                system_prompt=dynamic,
                max_turns=max_turns,
                shared_memory=memory,
                tools=_transition_tools(event, data, phase_pairs(name)),
            )
            if event.is_set():
                summary = data.get("summary")
                outcome = data.get("outcome")
                if isinstance(summary, str) and isinstance(outcome, str):
                    return outcome, summary
        raise RuntimeError(f"phase {name} exhausted transition attempts")

    async def _phase(self, ctx: MobileContext, memory: ShortTermMemory, name: str) -> MobileState:
        """Run one phase, record what it established and move the cursor."""
        outcome, summary = await self._invoke(ctx, name, memory)
        ctx.phase_outputs[name] = summary
        if name not in ctx.completed_phases:
            ctx.completed_phases.append(name)
        ctx.phase_history.append({"phase": name, "outcome": outcome, "summary": summary})
        if name == "implementation_plan":
            missing = [phase for phase in PHASES[:7] if not ctx.phase_outputs.get(phase)]
            if missing:
                raise ValueError(f"implementation plan prerequisites missing: {missing}")
            if ctx.audit_only:
                if outcome != "audit_ready":
                    raise ValueError("audit-only must select audit_plan_ready")
                target = MobileState.FINAL_REPORT
            elif outcome == "approval_ready":
                target = MobileState.SCOPE_APPROVAL
            else:
                raise ValueError("implementation plan must select plan_ready_for_approval")
        elif name == "scope_approval":
            target = (
                MobileState.IMPLEMENTATION
                if outcome == "approved"
                else MobileState.IMPLEMENTATION_PLAN
            )
        elif name == "refinement_verification":
            target = (
                MobileState.FINAL_REPORT if outcome == "verified" else MobileState.IMPLEMENTATION
            )
        else:
            target = _NEXT[name]
        if ctx.audit_only and target in _AUDIT_EXCLUDED_STATES:
            raise ValueError("audit-only branch cannot reach implementation")
        ctx.state = target
        self._boundary(ctx, name, None if target.is_terminal else target.phase_name, outcome)
        return target

    async def _drive(self, ctx: MobileContext, memory: ShortTermMemory) -> MobileContext:
        """Run phases from the cursor until the workflow is complete."""
        handle = self._cfg.workflow_handle
        if handle:
            handle.attach_context(ctx)
        state = ctx.state
        while not state.is_terminal:
            if ctx.audit_only and state in _AUDIT_EXCLUDED_STATES:
                raise ValueError(f"audit-only topology cannot enter {state.phase_name}")
            ctx.state = state
            ctx.phase_iteration += 1
            state = await self._phase(ctx, memory, state.phase_name)
        ctx.state = state
        if handle:
            handle.attach_context(ctx)
        return ctx

    def _memory(self, remembered: ShortTermMemory | None = None) -> ShortTermMemory:
        """The session's memory, else *remembered*, else a fresh one."""
        from lauren_ai._memory import ShortTermMemory

        return (
            self._cfg.session_memory
            or remembered
            or ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )

    async def run(self, intent: str) -> MobileContext:
        params = self._cfg.params
        scope, audit = (
            (params.scope, params.audit_only)
            if isinstance(params, MobileFriendlyParams)
            else ("entire application", False)
        )
        memory = self._memory()
        handle = self._cfg.workflow_handle
        ctx = MobileContext(
            intent=intent,
            scope=scope,
            audit_only=audit,
            run_id=handle.run_id if handle else uuid.uuid4().hex,
            selected_phase_names=list(active_phases(PHASES, audit)),
            profile="audit" if audit else "implementation",
            shared_memory=memory,
        )
        self._phase_executor._run_id = ctx.run_id
        return await self._drive(ctx, memory)

    async def resume(self, context: object) -> MobileContext:
        if not isinstance(context, MobileContext):
            raise TypeError("mobile_friendly resume requires MobileContext")
        # A restored cursor is checked before anything can call a tool.
        active = self._active(context)
        cursor = context.state.phase_name
        if not context.state.is_terminal and cursor not in active:
            raise ValueError(
                f"restored phase {cursor!r} is excluded from the selected workflow topology"
            )
        memory = self._memory(context.shared_memory)
        context.shared_memory = memory
        context.selected_phase_names = list(active)
        resolution = reconcile_phase_cursor(
            active,
            cursor,
            completed_phases=context.completed_phases,
            terminal_phase="complete",
        )
        if resolution.phase_name == "complete":
            context.state = MobileState.COMPLETE
        elif resolution.phase_name:
            context.state = MobileState[resolution.phase_name.upper()]
        self._phase_executor._run_id = context.run_id
        return await self._drive(context, memory)
