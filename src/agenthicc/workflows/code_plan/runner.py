"""CodePlanRunner — explicit state-machine runner for the code_plan workflow.

The state machine mirrors the pattern:

    state = CodePlanState.PLAN
    while not state.is_terminal:
        match state:
            case PLAN:      state = await self._plan(ctx)
            case EXECUTE:   state = await self._execute(ctx)
            case REVIEW:    state = await self._review(ctx)
            case SUMMARIZE: state = await self._summarize(ctx)

Each phase method owns its own retry loop and returns the next state.
All routing is explicit Python — no string lookups, no tristate `approved`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, TypedDict

from agenthicc.runners.failure_kinds import failure_reason
from agenthicc.workflows.base_runner import BaseWorkflowRunner
from agenthicc.workflows.code_plan.state import CodePlanContext, CodePlanState
from agenthicc.tools.base import ToolLike, tool_name

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory
    from agenthicc.tools.surface import ToolSurface
    from agenthicc.workflows.config import WorkflowConfig
    from agenthicc.workflows.plugin import WorkflowRun
    from agenthicc.tui.runtime.mode_manager import ModeManager

log = logging.getLogger(__name__)

# ── type alias for tool objects (no formal base class in lauren-ai yet) ────────
# Gap (lauren-ai): tools are @_tool()-decorated callables with no public ABC.
# list[object] is the most precise non-Any annotation available.
_ToolList = list[ToolLike]


class _TurnOptions(TypedDict, total=False):
    """Optional routing fields accepted by the phase turn boundary."""

    phase_name: str
    model_override: str


# ── default retry caps ────────────────────────────────────────────────────────

_MAX_PLAN_ATTEMPTS: int = 10
_MAX_EXECUTE_ATTEMPTS: int = 10
_MAX_REVIEW_ATTEMPTS: int = 10

# ── system prompts ────────────────────────────────────────────────────────────

_PLAN_PROMPT: str = (
    "You are in the PLANNING phase. The original user intent is provided below. "
    "Explore only the parts of the codebase directly relevant to it — do not "
    "do a general repository survey. Produce a focused implementation plan that "
    "addresses exactly what was asked, nothing more. Use request_plan_approval() "
    "to present the plan for human review, and finalize_plan() once it is approved.\n\n"
    "If the user's message is a question, an explanation request, a read-only "
    "query, or any intent that cannot be turned into concrete implementation steps, "
    "call exit_code_plan(suggestion) immediately — do not attempt to produce a plan. "
    "Reserve planning for tasks that genuinely require file changes, commands, or "
    "multi-step implementation."
)
_PLAN_REMINDER: str = (
    "You have not yet finalized the plan. The original user intent is in your "
    "system prompt. Return to that task, develop or refine your implementation "
    "plan, present it with request_plan_approval(plan), and once approved call "
    "finalize_plan(plan)."
)

_EXECUTE_PROMPT: str = (
    "You are in the EXECUTION phase. The original user intent and the approved "
    "plan are provided below — implement the plan step by step using tools. "
    "Do NOT re-explore or re-plan. When ALL tasks are complete, call "
    "mark_execute_complete() with a brief summary. Do not stop without calling it."
)
_EXECUTE_REMINDER: str = (
    "Continue implementing — you have not yet called mark_execute_complete(). "
    "The original user intent and approved plan are in your system prompt. "
    "Resume from where you left off and complete all remaining tasks. "
    "Call mark_execute_complete() once everything is done."
)

_REVIEW_PROMPT: str = (
    "You are in the REVIEW phase. The EXECUTE phase has just completed. "
    "The original user intent, approved plan, and execution summary are provided "
    "below. Inspect the changes that were made and run the tests. Call "
    "approve_review(summary) if all tests pass and the code is correct, or "
    "reject_review(reason) if there are issues that need fixing. "
    "You MUST call one of these two tools."
)
_REVIEW_REMINDER: str = (
    "You have not yet called approve_review() or reject_review(). "
    "The original user intent, approved plan, and execution summary are in your "
    "system prompt. Review the implementation now and call approve_review(summary) "
    "if everything is correct, or reject_review(reason) if there are issues."
)

_SUMMARIZE_PROMPT: str = (
    "You are in the SUMMARY phase. The original user intent is provided below. "
    "Write a concise summary of what was planned, implemented, and verified."
)

# Immutable workflow policy.  Phase instructions, the user intent, tool
# results, review feedback, and retry reminders are supplied through the
# dynamic context block by ``PromptContract``.  Keeping this policy separate
# means the built-in code-plan phases and callers that use the default
# ``run_phase`` path do not turn changing phase state into stable prompt text.
CACHE_CONTRACT: str = """
[CODE_PLAN CACHE CONTRACT]
Keep the code-plan workflow policy, safety rules, capability rules, and
transition semantics unchanged across PLAN, EXECUTE, REVIEW, and SUMMARIZE.
The current phase, user request, plan, execution results, review feedback,
questions, answers, and retry details are dynamic context. Do not put those
changing values into this stable contract, prepend messages to shared history,
rewrite old conversation entries, or place rolling summaries here.

Ask the user a focused clarifying question through the existing ask_user tool
whenever a missing or ambiguous requirement could materially change the result.
If ask_user returns timed_out=true, make the safest best-effort decision from
available context, explicitly state the assumption, and do not pretend the user
answered or repeat the same question solely because it timed out. A timeout is
not a phase transition or permission approval. The question policy is stable,
while each actual question, answer, and timeout remains dynamic. Prompt caching never replaces
capability filtering, approval, or tool authorization.
""".strip()

_PHASE_INDEX: dict[str, int] = {
    "plan": 0,
    "execute": 1,
    "review": 2,
    "summarize": 3,
}


class CodePlanRunner(BaseWorkflowRunner):
    """State-machine runner for the code_plan workflow.

    Subclasses override ``workflow_name`` and ``total_phases`` so that
    ``app_state.workflow_run`` always reflects the actual running workflow name
    rather than the hardcoded ``"code_plan"`` string.

    Parameters
    ----------
    config:
        WorkflowConfig holding all session-scoped singletons.
    mode_manager:
        ModeManager for per-phase mode overrides (None = headless).
    """

    #: Workflow name written to app_state.workflow_run.  Subclasses must
    #: override this to match their WorkflowPlugin.name.
    workflow_name: str = "code_plan"
    #: Total number of phases shown in the "N/M" status-bar counter.
    total_phases: int = 4

    # Per-phase model overrides (PRD-115).  Empty string = use global execution.model.
    # Override as class attributes in subclasses, or set via TOML:
    #   [workflows.code_plan]
    #   plan_model = "deepseek-v4-pro"
    plan_model: str = ""
    execute_model: str = ""
    review_model: str = ""
    summary_model: str = ""

    def __init__(
        self,
        config: WorkflowConfig,
        mode_manager: ModeManager | None = None,
    ) -> None:
        self._cfg: WorkflowConfig = config
        self._mode_manager: ModeManager | None = mode_manager
        self._run_id: str = ""
        # The exception behind ctx.fail_reason: the reason is the turn's safe
        # copy (TUX-08), while the workflow failure is classified from the
        # exception's status and provider metadata.
        self._turn_failure: BaseException | None = None
        # Tool schemas are immutable for a cache epoch.  Cache the canonical
        # session bundle, then apply the current mode's capability ceiling to
        # the cached bundle on each request.  This avoids rebuilding plugin,
        # MCP, browser, and memory tool objects for every composite phase.
        self._phase_catalog: tuple[ToolSurface, tuple[ToolLike, ...]] | None = None
        self._phase_visibility: tuple[tuple[str, ...], tuple[ToolLike, ...]] | None = None
        self._tool_cache_epoch: int = 0
        self._tool_cache_epoch_reason: str = "initial"

        # Gap (lauren-ai): no public model_id accessor on AgentRunnerBase.
        _transport_cfg = getattr(getattr(config.agent_runner, "_transport", None), "_config", None)
        self._model_id: str = (
            getattr(_transport_cfg, "model", None) or config.cfg.execution.effective_model()
        )

    def _record_turn_failure(self, exc: BaseException) -> str:
        """Remember *exc* for the failure checkpoint; return its safe reason."""
        self._turn_failure = exc
        return failure_reason(exc)

    # ── public entry points ───────────────────────────────────────────────────

    async def run(self, intent: str) -> CodePlanContext:
        from lauren_ai._memory import ShortTermMemory
        from agenthicc.kernel import Event
        from agenthicc.workflows.plugin import WorkflowRun

        session_memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        handle = self._cfg.workflow_handle
        run_id: str = handle.run_id if handle is not None else uuid.uuid4().hex
        self._run_id = run_id

        ctx: CodePlanContext = CodePlanContext(
            intent=intent,
            run_id=run_id,
            shared_memory=session_memory,
        )
        if handle is not None:
            handle.attach_context(ctx)
            # Record the first durable phase before the first provider/tool
            # turn. The phase helper will advance the iteration when it enters
            # PLAN for real.
            handle.update_phase("plan", 0, 0)

        wf_run: WorkflowRun = WorkflowRun(
            run_id=run_id,
            workflow_name=self.workflow_name,
            intent=intent,
            current_phase="plan".title(),
            total_phases=self.total_phases,
        )
        self._cfg.app_state.workflow_run.set(wf_run)

        await self._cfg.processor.emit(
            Event.create(
                "WorkflowRunStarted",
                {
                    "run_id": run_id,
                    "workflow_name": self.workflow_name,
                    "intent": intent,
                    "phase_names": ["plan", "execute", "review", "summarize"],
                },
            )
        )

        state: CodePlanState = CodePlanState.PLAN

        try:
            while not state.is_terminal:
                phase_name: str = state.name.lower()
                wf_run = dataclasses.replace(
                    wf_run,
                    current_phase=phase_name,
                    current_phase_index=_PHASE_INDEX.get(phase_name, 0),
                )
                self._cfg.app_state.workflow_run.set(wf_run)

                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseStarted",
                        {
                            "run_id": run_id,
                            "phase_name": phase_name,
                            "workflow_name": self.workflow_name,
                        },
                    )
                )

                match state:
                    case CodePlanState.PLAN:
                        state = await self._plan(ctx)
                    case CodePlanState.EXECUTE:
                        state = await self._execute(ctx)
                    case CodePlanState.REVIEW:
                        state = await self._review(ctx)
                    case CodePlanState.SUMMARIZE:
                        state = await self._summarize(ctx)
                ctx.state = state
                if handle is not None and not state.is_terminal:
                    # The transition tool and its resulting typed state are a
                    # durable boundary. Save the next state before entering
                    # its provider turn so a crash cannot replay the prior
                    # phase's side effects.
                    next_phase = state.name.lower()
                    handle.attach_context(ctx)
                    handle.update_phase(
                        next_phase,
                        _PHASE_INDEX.get(next_phase, 0),
                        ctx.phase_iteration,
                    )

                next_label: str | None = state.name.lower() if not state.is_terminal else None
                await self._cfg.processor.emit(
                    Event.create(
                        "WorkflowPhaseCompleted",
                        {
                            "run_id": run_id,
                            "phase_name": phase_name,
                            "role": "auto",
                            "full_text": "",
                            "approved": None,
                            "structured": {},
                            "edge_label": next_label,
                            "metadata": {
                                "command_outcomes": list(ctx.command_outcomes),
                                "execute_mode": ctx.execute_mode,
                            },
                        },
                    )
                )
                self._cfg.app_state.workflow_run.set(wf_run)
                log.info("code_plan: %s → %s", phase_name, state.name)

            if state == CodePlanState.COMPLETE:
                final_status = "complete"
            elif state == CodePlanState.EXITED:
                final_status = "exited"
            else:
                final_status = "failed"

            if state == CodePlanState.FAILED and handle is not None:
                from agenthicc.runners.workflow_handle import classify_workflow_failure

                failure = self._turn_failure or ctx.fail_reason or "code_plan phase failed"
                checkpoint = handle.finalize_failure(
                    failure,
                    kind=classify_workflow_failure(failure).kind,
                )
                final_status = "paused" if checkpoint is not None else "failed"

            wf_run = dataclasses.replace(wf_run, status=final_status, current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)

            if state == CodePlanState.FAILED and ctx.fail_reason:
                self._cfg.conv_store.append_event(
                    "error", {"message": f"code_plan failed: {ctx.fail_reason}"}
                )

            await self._cfg.processor.emit(
                Event.create(
                    "WorkflowRunCompleted",
                    {
                        "run_id": run_id,
                        "workflow_name": self.workflow_name,
                        "phases_run": len(wf_run.phase_history),
                        "status": final_status,
                    },
                )
            )

        except (asyncio.CancelledError, KeyboardInterrupt):
            if handle is not None and handle.is_pause_requested():
                wf_run = dataclasses.replace(wf_run, status="paused")
                handle.attach_context(ctx)
            else:
                wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            raise
        except Exception as exc:
            log.error("CodePlanRunner error: %s", exc, exc_info=True)
            from agenthicc.runners.workflow_handle import classify_workflow_failure

            checkpoint = (
                handle.finalize_failure(
                    exc,
                    kind=classify_workflow_failure(exc).kind,
                )
                if handle is not None
                else None
            )
            wf_run = dataclasses.replace(
                wf_run,
                status="paused" if checkpoint is not None else "failed",
                current_phase=handle.current_phase if checkpoint and handle is not None else None,
            )
            self._cfg.app_state.workflow_run.set(wf_run)
            self._cfg.conv_store.append_event(
                "error",
                {"message": str(exc)},
                event_id=getattr(exc, "_agenthicc_error_event_id", None),
            )
            # Preserve the session-owned failure boundary. A typed context has
            # already been attached before phase work, so the owner can pause
            # this exact run for any unexpected exception here.
            raise

        if handle is not None:
            if wf_run.status in {"complete", "exited"}:
                handle.mark_terminal("complete")
                if handle.checkpoint_supported:
                    handle.save_checkpoint(reason=wf_run.status)
        return ctx  # PRD-114: subclasses receive typed context via super().run()

    async def resume(self, context: object) -> None:
        """Resume a typed checkpoint context or the legacy generic context."""
        from lauren_ai._memory import ShortTermMemory
        from agenthicc.workflows.plugin import WorkflowContext, WorkflowRun

        handle = self._cfg.workflow_handle
        session_memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        if isinstance(context, CodePlanContext):
            ctx = context
            ctx.shared_memory = session_memory
            state = ctx.state
        elif isinstance(context, WorkflowContext):
            # WorkflowContext predates the typed state/checkpoint contract.
            # Its phase-output projection is insufficient to restore rejection
            # branches, iterations, command outcomes, and the exact cursor.
            raise TypeError(
                "code_plan resume requires CodePlanContext; the legacy generic "
                "context has no exact recoverable state"
            )
        else:
            raise TypeError("workflow resume requires a WorkflowContext")
        self._run_id = ctx.run_id
        if handle is not None:
            handle.attach_context(ctx)
        wf_run: WorkflowRun = WorkflowRun(
            run_id=ctx.run_id,
            workflow_name=self.workflow_name,
            intent=ctx.intent,
            current_phase=state.name.lower(),
            total_phases=self.total_phases,
        )
        self._cfg.app_state.workflow_run.set(wf_run)

        try:
            while not state.is_terminal:
                ctx.state = state
                match state:
                    case CodePlanState.PLAN:
                        state = await self._plan(ctx)
                    case CodePlanState.EXECUTE:
                        state = await self._execute(ctx)
                    case CodePlanState.REVIEW:
                        state = await self._review(ctx)
                    case CodePlanState.SUMMARIZE:
                        state = await self._summarize(ctx)
                ctx.state = state
                if handle is not None and not state.is_terminal:
                    handle.attach_context(ctx)
                    next_phase = state.name.lower()
                    handle.update_phase(
                        next_phase,
                        _PHASE_INDEX.get(next_phase, 0),
                        ctx.phase_iteration,
                    )
        except (asyncio.CancelledError, KeyboardInterrupt):
            if handle is not None and handle.is_pause_requested():
                handle.attach_context(ctx)
                wf_run = dataclasses.replace(wf_run, status="paused")
            else:
                wf_run = dataclasses.replace(wf_run, status="failed", current_phase=None)
            self._cfg.app_state.workflow_run.set(wf_run)
            raise

        if state == CodePlanState.COMPLETE:
            final: str = "complete"
        elif state == CodePlanState.EXITED:
            final = "exited"
        else:
            final = "failed"
        if final == "failed" and handle is not None:
            from agenthicc.runners.workflow_handle import classify_workflow_failure

            failure = self._turn_failure or ctx.fail_reason or "code_plan phase failed"
            checkpoint = handle.finalize_failure(
                failure,
                kind=classify_workflow_failure(failure).kind,
            )
            final = "paused" if checkpoint is not None else "failed"
        wf_run = dataclasses.replace(wf_run, status=final, current_phase=None)
        self._cfg.app_state.workflow_run.set(wf_run)
        if handle is not None:
            if final in {"complete", "exited"}:
                handle.mark_terminal("complete")
            if final in {"complete", "exited"} and handle.checkpoint_supported:
                handle.save_checkpoint(reason=final)

    # ── phase methods ─────────────────────────────────────────────────────────

    async def _plan(self, ctx: CodePlanContext) -> CodePlanState:
        """Loop until finalize_plan() or exit_code_plan() fires; return EXECUTE, EXITED, or FAILED."""
        from agenthicc.workflows.code_plan.phase_tools import (
            make_planner_tools,
            make_questions_tool,
        )

        ctx.command_outcomes.clear()

        self._set_phase("plan", 0, ctx)
        exit_event: asyncio.Event = asyncio.Event()

        for attempt in range(1, _MAX_PLAN_ATTEMPTS + 1):
            plan_event: asyncio.Event = asyncio.Event()
            plan_data: dict[str, object] = {}

            tools: _ToolList = list(self._base_tools())
            tools.extend(
                make_planner_tools(
                    self._cfg.approval_svc,
                    plan_event,
                    plan_data,
                    exit_event=exit_event,
                )
            )
            tools.extend(make_questions_tool(self._cfg.approval_svc))
            text: str = ctx.intent if attempt == 1 else _PLAN_REMINDER

            try:
                await self._run_turn(
                    text,
                    tools=tools,
                    mode=None,
                    system_prompt=_PLAN_PROMPT + f"\n\n[USER INTENT]\n{ctx.intent}",
                    max_turns=20,
                    ctx=ctx,
                    phase_name="plan",
                    model_override=self._phase_model("plan"),
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as exc:
                # A turn error is already retry-exhausted at the provider-step
                # boundary. Keep its diagnostic and let it propagate: ``run()``
                # hands it to the failure finalizer with the context still on this
                # phase, so the run is paused here and ``resume()`` re-enters it. A
                # terminal FAILED state would leave nothing to resume into.
                ctx.fail_reason = self._record_turn_failure(exc)
                log.error("_plan turn error on attempt %d: %s", attempt, exc)
                raise

            # Exit takes priority — check before plan finalization.
            if exit_event.is_set():
                return CodePlanState.EXITED

            if plan_event.is_set() and "plan" in plan_data:
                plan = plan_data["plan"]
                if isinstance(plan, str):
                    ctx.plan = plan
                execute_mode = plan_data.get("execute_mode", "Safe")
                ctx.execute_mode = (
                    execute_mode
                    if isinstance(execute_mode, str) and execute_mode in {"Safe", "Yolo"}
                    else "Safe"
                )
                return CodePlanState.EXECUTE

        ctx.fail_reason = (
            f"Plan phase exhausted {_MAX_PLAN_ATTEMPTS} attempts without finalization."
        )
        return CodePlanState.FAILED

    async def _execute(self, ctx: CodePlanContext) -> CodePlanState:
        """Loop until mark_execute_complete() fires; return REVIEW or FAILED."""
        from agenthicc.workflows.code_plan.phase_tools import (
            make_executor_tools,
            make_questions_tool,
        )

        self._set_phase("execute", 1, ctx)
        ctx.command_outcomes.clear()

        # Embed intent + approved plan in the system prompt so every retry turn
        # has full context, independent of conversation-history trimming.
        system_prompt: str = (
            _EXECUTE_PROMPT
            + f"\n\n[USER INTENT]\n{ctx.intent}"
            + f"\n\n[APPROVED PLAN]\n{ctx.plan}"
        )

        for attempt in range(1, _MAX_EXECUTE_ATTEMPTS + 1):
            ctx.command_outcomes.clear()
            execute_event: asyncio.Event = asyncio.Event()
            execute_data: dict[str, object] = {}

            tools: _ToolList = list(self._base_tools(ctx.execute_mode)) + list(
                make_executor_tools(execute_event, execute_data)
            )
            tools.extend(make_questions_tool(self._cfg.approval_svc))
            text: str = (
                f"[PLAN]\n{ctx.plan}\n\nTask: {ctx.intent}" if attempt == 1 else _EXECUTE_REMINDER
            )

            try:
                await self._run_turn(
                    text,
                    tools=tools,
                    mode=ctx.execute_mode,
                    system_prompt=system_prompt,
                    max_turns=40,
                    ctx=ctx,
                    phase_name="execute",
                    model_override=self._phase_model("execute"),
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as exc:
                # Stop this phase after a retry-exhausted turn error. The
                # session owner finalizes the already-attached context.
                ctx.fail_reason = self._record_turn_failure(exc)
                log.error("_execute turn error on attempt %d: %s", attempt, exc)
                raise

            command_error = self._command_gate_error(ctx.command_outcomes)
            if command_error is not None:
                ctx.fail_reason = command_error
                continue
            if execute_event.is_set():
                summary = execute_data.get("summary", "")
                ctx.execute_summary = summary if isinstance(summary, str) else ""
                return CodePlanState.REVIEW

        ctx.fail_reason = f"Execute phase exhausted {_MAX_EXECUTE_ATTEMPTS} attempts."
        return CodePlanState.FAILED

    async def _review(self, ctx: CodePlanContext) -> CodePlanState:
        """Loop until approve_review() or reject_review() fires; return SUMMARIZE, EXECUTE, or FAILED."""
        from agenthicc.workflows.code_plan.phase_tools import (
            make_reviewer_tools,
            make_questions_tool,
        )

        ctx.command_outcomes.clear()

        self._set_phase("review", 2, ctx)

        # Embed accumulated context in the system prompt so every retry turn
        # has the full picture, independent of conversation-history trimming.
        system_prompt: str = _REVIEW_PROMPT + f"\n\n[USER INTENT]\n{ctx.intent}"
        if ctx.plan:
            system_prompt += f"\n\n[APPROVED PLAN]\n{ctx.plan}"
        if ctx.execute_summary:
            system_prompt += f"\n\n[EXECUTION SUMMARY]\n{ctx.execute_summary}"

        for attempt in range(1, _MAX_REVIEW_ATTEMPTS + 1):
            review_event: asyncio.Event = asyncio.Event()
            review_data: dict[str, object] = {}

            tools: _ToolList = list(self._base_tools()) + list(
                make_reviewer_tools(review_event, review_data)
            )
            tools.extend(make_questions_tool(self._cfg.approval_svc))
            text: str = (
                (
                    f"Execution complete. Review the implementation for: {ctx.intent}"
                    + (
                        f"\n\nExecution summary: {ctx.execute_summary}"
                        if ctx.execute_summary
                        else ""
                    )
                )
                if attempt == 1
                else _REVIEW_REMINDER
            )

            try:
                await self._run_turn(
                    text,
                    tools=tools,
                    mode=None,
                    system_prompt=system_prompt,
                    max_turns=8,
                    ctx=ctx,
                    phase_name="review",
                    model_override=self._phase_model("review"),
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                raise
            except Exception as exc:
                # Stop this phase after a retry-exhausted turn error. The
                # session owner finalizes the already-attached context.
                ctx.fail_reason = self._record_turn_failure(exc)
                log.error("_review turn error on attempt %d: %s", attempt, exc)
                raise

            if review_event.is_set():
                action_value = review_data.get("action", "reject")
                action: str = action_value if isinstance(action_value, str) else "reject"
                if action == "approve":
                    summary = review_data.get("summary", "")
                    ctx.review_summary = summary if isinstance(summary, str) else ""
                    return CodePlanState.SUMMARIZE
                reason = review_data.get("reason", "")
                ctx.rejection_reason = reason if isinstance(reason, str) else ""
                return CodePlanState.EXECUTE

        ctx.fail_reason = f"Review phase exhausted {_MAX_REVIEW_ATTEMPTS} attempts."
        return CodePlanState.FAILED

    async def _summarize(self, ctx: CodePlanContext) -> CodePlanState:
        """Run the summary turn; an error leaves the run paused here, to be resumed."""
        from agenthicc.workflows.code_plan.phase_tools import make_questions_tool

        self._set_phase("summarize", 3, ctx)
        ctx.command_outcomes.clear()
        text: str = (
            f"Task: {ctx.intent}\n\n"
            f"What was implemented: {ctx.execute_summary or '(see conversation)'}\n"
            f"Review verdict: {ctx.review_summary or 'approved'}"
        )
        try:
            tools = list(self._base_tools())
            tools.extend(make_questions_tool(self._cfg.approval_svc))
            await self._run_turn(
                text,
                tools=tools,
                mode=None,
                system_prompt=_SUMMARIZE_PROMPT + f"\n\n[USER INTENT]\n{ctx.intent}",
                max_turns=4,
                ctx=ctx,
                phase_name="summarize",
                model_override=self._phase_model("summarize"),
            )
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except Exception as exc:
            log.error("_summarize error: %s", exc)
            ctx.fail_reason = self._record_turn_failure(exc)
            raise
        return CodePlanState.COMPLETE

    # ── public extension API (PRD-114) ────────────────────────────────────────

    async def run_phase(
        self,
        *,
        intent: str,
        text: str,
        system_prompt: str,
        stable_system_prompt: str = "",
        mode: str | None = None,
        max_turns: int = 10,
        shared_memory: "ShortTermMemory | None" = None,
        tools: Sequence[ToolLike] | None = None,
        model_override: str = "",
    ) -> None:
        """Execute one additional agent phase using this runner's tool set.

        This is the **stable public surface** for custom and composite workflow
        runners.  It delegates to the private ``_run_turn()`` + ``_base_tools()``
        so that internal implementation details remain free to change.

        ``system_prompt`` is the complete phase-specific prompt supplied by
        the custom phase function. It is not automatically merged with or
        replaced by ``PhaseSpec.system_prompt_override``: specialized runners
        own their phase methods, so this explicit argument is authoritative.
        If a custom runner wants to reuse a ``PhaseSpec`` override, it must
        read that spec and pass its value here. The shared base system prompt,
        requirements-clarification policy, transition instructions, and cache
        contract are still added by the turn boundary.

        A custom runner drives its own state machine and calls this once per
        phase, passing that phase's transition tools through *tools*; after the
        call it checks whether its own ``asyncio.Event`` was set.  That keeps the
        "transitions only via tool calls" rule available to workflow authors
        without exposing any private turn machinery.

        Parameters
        ----------
        intent:
            The original user intent string — included in the system prompt so
            the agent keeps the original goal in context.
        text:
            The user-turn text sent to the LLM for this phase.  Typically
            includes key outputs from prior phases (plan, execute summary, …).
        system_prompt:
            Full phase-specific prompt for this custom phase. It replaces any
            role default and is independent of ``PhaseSpec`` metadata unless
            the custom runner explicitly reads that metadata.
        stable_system_prompt:
            Optional immutable workflow contract appended to the stable system
            prefix for prompt caching.  Phase-specific instructions belong in
            ``system_prompt`` and remain dynamic. Do not put phase state,
            artifacts, questions, answers, or rolling summaries in this value.
            The default workflow cache and user-question policies are always
            included.
        mode:
            Optional mode name (e.g. ``"Yolo"``) to switch for this phase.
            Restored automatically on exit.
        max_turns:
            Maximum LLM sub-turns (tool-call → response cycles).
        shared_memory:
            ``ShortTermMemory`` instance to use.  Pass ``ctx.shared_memory``
            to carry the full prior conversation context into this phase.
            ``None`` creates an isolated memory for this phase only.
        tools:
            Extra phase-local tools appended to the session tool set — normally
            the ``@tool()`` closures that end this phase.  ``None`` uses the
            session tools alone.
        """
        from lauren_ai._memory import ShortTermMemory as _STM
        from agenthicc.workflows.code_plan.state import CodePlanContext

        # Build a minimal CodePlanContext so the turn has a shared_memory.
        _sm = (
            shared_memory
            if shared_memory is not None
            else _STM(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        _ctx = CodePlanContext(
            intent=intent,
            run_id=self._run_id or "extension",
            shared_memory=_sm,
        )
        from agenthicc.workflows.code_plan.phase_tools import make_questions_tool

        phase_tools: _ToolList = list(self._base_tools(mode))
        phase_tools.extend(make_questions_tool(self._cfg.approval_svc))
        if tools:
            phase_tools.extend(tools)
        active_phase = getattr(self, "_active_phase_name", "")
        active_model = model_override or (self._phase_model(active_phase) if active_phase else "")
        turn_options: _TurnOptions = {}
        # Keep the historical call shape for downstream subclasses/tests that
        # replace _run_turn with the pre-PRD-177 signature.  The new routing
        # metadata is supplied only when this phase actually declares it.
        if active_phase or active_model:
            turn_options = {"phase_name": active_phase, "model_override": active_model}
        # PRD-126: composite-workflow phases get transport retry too.
        if stable_system_prompt:
            await self._run_turn(
                text,
                tools=phase_tools,
                mode=mode,
                system_prompt=system_prompt,
                stable_system_prompt=stable_system_prompt,
                max_turns=max_turns,
                ctx=_ctx,
                **turn_options,
            )
        else:
            # Keep compatibility with downstream subclasses/tests overriding
            # the historical _run_turn signature.
            await self._run_turn(
                text,
                tools=phase_tools,
                mode=mode,
                system_prompt=system_prompt,
                max_turns=max_turns,
                ctx=_ctx,
                **turn_options,
            )

    # ── phase helpers (PRD-115) ───────────────────────────────────────────────

    def _phase_model(self, phase_name: str) -> str:
        """Return the model override for *phase_name*, or '' for global default.

        Priority:
        1. ``WorkflowParams.model_for_phase()`` — populated from TOML / CLI.
        2. Class attribute ``{phase_name}_model`` — static subclass default.
        3. Empty string — caller falls back to global ``execution.model``.
        """
        if self._cfg.params is not None:
            m = self._cfg.params.model_for_phase(phase_name, "")
            if m:
                return m
        return getattr(self, f"{phase_name}_model", "") or ""

    def _set_phase(self, phase_name: str, phase_index: int, ctx: CodePlanContext) -> None:
        """Update all workflow TUI state for the current phase in one call."""
        try:
            ctx.state = CodePlanState[phase_name.upper()]
        except KeyError:
            # Composite runners may reuse this helper for an extension phase;
            # leave the typed code_plan state unchanged in that case.
            pass
        ctx.phase_iteration += 1
        handle = self._cfg.workflow_handle
        if handle is not None:
            handle.attach_context(ctx)
            handle.update_phase(phase_name, phase_index, ctx.phase_iteration)
        self._cfg.app_state.update_workflow_phase(
            workflow_name=self.workflow_name,
            phase_name=phase_name,
            phase_index=phase_index,
            total_phases=self.total_phases,
            run_id=ctx.run_id,
            intent=ctx.intent,
            model_id=self._phase_model(phase_name) or self._model_id,
        )

    # ── helpers ───────────────────────────────────────────────────────────────

    async def _run_turn(
        self,
        text: str,
        *,
        tools: _ToolList,
        mode: str | None,
        system_prompt: str,
        stable_system_prompt: str = "",
        max_turns: int,
        ctx: CodePlanContext,
        phase_name: str = "",
        model_override: str = "",
    ) -> None:
        """Run one agent turn, optionally switching mode for its duration.

        When *model_override* is non-empty, a modified copy of ``exec_cfg`` is
        built with ``model=model_override`` so that ``AgentTurnRunner._resolve_model()``
        picks up the per-phase model (PRD-115).
        """
        from agenthicc.runners.agent_turn import _run_agent_turn
        from agenthicc.workflows.plugin import (
            _WORKFLOW_USER_QUESTION_REMINDER,
            phase_transition_instruction,
        )
        from agenthicc.runners.prompt_contract import (
            build_workflow_prompt_contract,
            tool_name,
        )
        from agenthicc.tools.capabilities import ToolCapability, get_tool_capabilities

        original_mode = self._cfg.app_state.active_mode()
        if mode is not None and self._mode_manager is not None:
            # A phase override is executable configuration: never fall back to
            # the caller's mode when the declaration is unknown or internal.
            override_name = self._mode_manager.resolve_name(mode)
            self._mode_manager.set_by_name(override_name)

        # Build exec_cfg — replace model when a per-phase override is requested.
        _base_exec = self._cfg.cfg.execution
        exec_cfg = (
            dataclasses.replace(_base_exec, model=model_override)
            if model_override and dataclasses.is_dataclass(_base_exec)
            else _base_exec
        )

        if self._cfg.approval_svc is not None and ctx.shared_memory is not None:
            ctx.shared_memory.ensure_valid()

        from agenthicc.background.terminals import (
            reset_current_terminal_wait_policy,
            set_current_terminal_wait_policy,
        )

        policy = self._cfg.terminal_wait_policies.get(phase_name, "foreground")
        policy_token = set_current_terminal_wait_policy(policy)
        try:
            stable_tools: _ToolList = []
            phase_tools: _ToolList = []
            for tool in tools:
                name = tool_name(tool)
                capabilities = get_tool_capabilities(tool)
                is_transition = name != "ask_user" and ToolCapability.CONTROL in capabilities
                (phase_tools if is_transition else stable_tools).append(tool)
            prompt_contract = build_workflow_prompt_contract(
                workflow_name=self.workflow_name,
                stable_system_prefix=stable_system_prompt or CACHE_CONTRACT,
                phase_prompt=(
                    f"{system_prompt}\n\n"
                    f"{_WORKFLOW_USER_QUESTION_REMINDER}\n\n"
                    f"{phase_transition_instruction(tools, phase_name=phase_name)}"
                ),
                stable_tools=stable_tools,
                phase_tools=phase_tools,
                execution=exec_cfg,
            )
            record_contract = getattr(self._cfg.workflow_handle, "record_prompt_contract", None)
            if callable(record_contract):
                record_contract(prompt_contract)
            from agenthicc.runners.workflow_phase_subagents import run_phase_turn

            async def run_turn(message: str, wake_key: str | None) -> None:
                await _run_agent_turn(
                    message,
                    runner=self._cfg.agent_runner,
                    processor=self._cfg.processor,
                    session_memory=ctx.shared_memory,
                    conversation_id=self._cfg.conversation_id,
                    max_agent_turns=max_turns,
                    conv_store=self._cfg.conv_store,
                    app_state=self._cfg.app_state,
                    exec_cfg=exec_cfg,
                    skills=self._cfg.skills,
                    skill_permissions=self._cfg.cfg.agents.skill_permissions_for("auto"),
                    mention_cache=self._cfg.mention_cache,
                    extra_tools=tools,
                    tool_surface_generation=(
                        self._phase_catalog[0].generation
                        if self._phase_catalog is not None
                        else self._cfg.tool_surface.current().generation
                    ),
                    mcp_registry=self._cfg.mcp_registry,
                    subagent_registry=self._cfg.subagent_registry,
                    agent_config=self._cfg.cfg,
                    instructions=self._cfg.cfg.instructions,
                    agents_registry=self._cfg.agents_registry,
                    subagent_wake_key=wake_key,
                    active_agent="auto",
                    completed_turns=self._cfg.completed_turns,
                    approval_svc=self._cfg.approval_svc,
                    workspace_access=self._cfg.workspace_access,
                    output_collector=[],
                    command_outcomes=ctx.command_outcomes,
                    system_prompt_suffix=(
                        f"{system_prompt}\n\n"
                        f"{_WORKFLOW_USER_QUESTION_REMINDER}\n\n"
                        f"{phase_transition_instruction(tools, phase_name=phase_name)}"
                    ),
                    prompt_contract=prompt_contract,
                    memory_router=self._cfg.memory_router,
                    semantic_index=self._cfg.semantic_index,
                    next_queued_message=self._cfg.next_queued_message,
                    live_effort=self._cfg.live_effort,
                    usage_ledger=self._cfg.usage_ledger,
                    browser_manager=self._cfg.browser_manager,
                )

            await run_phase_turn(self._cfg, phase_name, ctx.shared_memory, tools, run_turn, text)
        finally:
            reset_current_terminal_wait_policy(policy_token)
            if mode is not None and self._mode_manager is not None:
                self._mode_manager.restore(original_mode)

    @staticmethod
    def _command_gate_error(outcomes: list[dict[str, object]]) -> str | None:
        latest: dict[str, dict[str, object]] = {}
        for outcome in outcomes:
            terminal_id = outcome.get("terminal_id")
            if isinstance(terminal_id, str):
                latest[terminal_id] = outcome
        considered = list(latest.values()) or outcomes
        for outcome in considered:
            if (
                outcome.get("state") != "exited"
                or outcome.get("ok") is not True
                or outcome.get("returncode") not in {0, None}
            ):
                state = str(outcome.get("state", "failed"))
                reason = str(
                    outcome.get("termination_reason") or outcome.get("stderr") or state
                ).strip()
                return f"required command did not succeed ({state}): {reason[:400]}"
        return None

    def _base_tools(self, mode: str | None = None) -> _ToolList:
        """Return the project tools a phase running under *mode* may use.

        *mode* is the phase's mode override, as passed to ``_run_turn``;
        ``None`` means the active mode.  The override is resolved, not
        activated, so building a bundle never publishes a mode change.
        """
        from agenthicc.tools.capabilities import get_tool_capabilities
        from agenthicc.tui.runtime.mode_manager import phase_mode
        from agenthicc.workflows.memory_tools import make_memory_tools

        mode_blocked = phase_mode(
            self._cfg.app_state.active_mode(), self._mode_manager, mode
        ).blocked_capabilities
        blocked_key = tuple(sorted(str(item) for item in mode_blocked))
        surface = self._cfg.tool_surface.current()
        catalog = self._phase_catalog
        if catalog is None or catalog[0] is not surface:
            if catalog is not None:
                self.invalidate_phase_tools(reason="tool_surface_reload")
            all_tools: _ToolList = list(self._cfg.extension_tools())
            if self._cfg.mcp_registry is not None:
                try:
                    all_tools.extend(self._cfg.mcp_registry.all_tools())
                except Exception:  # noqa: BLE001
                    pass
            # Memory tool schemas are stable.  Build them exactly once along
            # with the session tools; the returned list is copied below so a
            # caller cannot mutate the cache.
            all_tools.extend(make_memory_tools(self._cfg.memory_router, self._cfg.semantic_index))
            # Plugin and MCP discovery implementations may expose insertion
            # order rather than a contractually sorted order.  Canonicalize it
            # once at the epoch boundary so every phase sees the same schema
            # sequence and provider cache key.
            all_tools.sort(key=tool_name)
            catalog = (surface, tuple(all_tools))
            self._phase_catalog = catalog
        visible = self._phase_visibility
        if visible is not None and visible[0] == blocked_key:
            return list(visible[1])
        visible_tools = tuple(
            tool for tool in catalog[1] if not (get_tool_capabilities(tool) & mode_blocked)
        )
        self._phase_visibility = (blocked_key, visible_tools)
        return list(visible_tools)

    def invalidate_phase_tools(self, *, reason: str = "configuration_changed") -> None:
        """Start a new stable-tool cache epoch.

        MCP reloads, browser backend changes, and plugin configuration changes
        are genuine stable-contract changes.  They must explicitly invalidate
        the compiled bundle rather than rebuilding schemas opportunistically at
        every phase.  The epoch is diagnostic metadata; it never claims that a
        provider cache was actually hit.
        """
        self._phase_catalog = None
        self._phase_visibility = None
        self._tool_cache_epoch += 1
        self._tool_cache_epoch_reason = str(reason)[:256] or "configuration_changed"
