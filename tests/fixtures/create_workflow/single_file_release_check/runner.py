"""release_check — plan, verify, then report, with the whole workflow in this file.

Test fixture, not a layout to copy. This is the template ``create_workflow``
showed its author before PRD-271: the state enum, the context, the phase
prompts, the transition-tool factories, the phase methods, the runner and the
plugin all in ``runner.py``. Hand-written and already-published workflows still
look like this, so it must keep validating, loading and running; the layout
check now reports it with warnings and never rejects it.

Each transition tool accepts only ``summary: str``, records its fixed outcome
and bounded summary through ``record_phase_transition()``, and performs no work
verification. The VERIFY phase owns the release checks before submitting its
selected outcome.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import uuid
from collections.abc import Callable, Mapping
from enum import Enum, auto
from typing import TYPE_CHECKING

from agenthicc.workflows.code_plan.runner import CodePlanRunner
from agenthicc.workflows.phase_lifecycle import (
    PhaseAnnotation,
    PhaseBoundaryError,
    checkpoint_phase_boundary,
    publish_phase_annotation,
    reconcile_phase_cursor,
)
from agenthicc.workflows.checkpoint import topology_from_phase_specs
from agenthicc.workflows.phase_transition import record_phase_transition
from agenthicc.workflows.plugin import PhaseSpec, WorkflowInvocation, WorkflowParams, WorkflowPlugin

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory
    from agenthicc.tui.runtime.mode_manager import ModeManager
    from agenthicc.workflows.config import WorkflowConfig

log = logging.getLogger(__name__)

#: Bounded retries per phase — never loop forever waiting for a tool call.
_MAX_ATTEMPTS = 5

# Stable workflow policy.  Keep phase-specific instructions and current
# artifacts in the dynamic ``system_prompt`` argument to ``run_phase``.
CACHE_CONTRACT = """
[CACHE-STABLE WORKFLOW POLICY]
Keep this workflow contract unchanged across phases. Ask the user a focused
clarifying question through the existing `ask_user` tool whenever required
information is missing, ambiguous, or would materially change the result.
If `ask_user` returns `timed_out=true`, make the safest best-effort decision
from available context, record the assumption, and do not pretend the user
answered or repeat the same question solely because it timed out. A timeout is
not a phase transition or permission approval, and generated workflows must
not implement their own question timers. Wait for the answer when available;
do not guess. Use the parent session's
`WorkflowConfig.workspace_access` policy for every filesystem, mention, Git,
and command-working-directory access; never construct a second workspace
scope, allow-list, or unrestricted sandbox inside this workflow. Actual
questions and answers, phase state, and artifacts are dynamic context and do
not belong here. Use the parent session's `WorkflowConfig.conversation_id` and
injected session memory unchanged across every phase, retry, and resume; never
create a second conversation or replace the session memory.
""".strip()


class ReleaseState(Enum):
    """Every state this workflow can be in."""

    PLAN = auto()
    VERIFY = auto()
    REPORT = auto()
    COMPLETE = auto()  # terminal
    # Terminal for this local state machine; the session owner can still
    # checkpoint a valid typed context for resume.
    FAILED = auto()

    @property
    def is_terminal(self) -> bool:
        """True when no further phase should run."""
        return self in (ReleaseState.COMPLETE, ReleaseState.FAILED)


@dataclasses.dataclass
class ReleaseContext:
    """Data carried across every phase of one run."""

    intent: str
    plan: str = ""
    verdict: str = ""
    blocker: str = ""
    fail_reason: str = ""
    artifacts: dict[str, str] = dataclasses.field(default_factory=dict)
    run_id: str = ""
    state: ReleaseState = ReleaseState.PLAN
    phase_iteration: int = 0
    plan_version: str = "release_check.v1"
    phase_attempts: dict[str, int] = dataclasses.field(default_factory=dict)
    completed_phases: list[str] = dataclasses.field(default_factory=list)
    phase_history: list[dict[str, object]] = dataclasses.field(default_factory=list)
    last_boundary: dict[str, object] = dataclasses.field(default_factory=dict)
    # Session memory is injected by the session and deliberately excluded from
    # the checkpoint payload. The restore hook reattaches the supplied object.
    shared_memory: ShortTermMemory | None = dataclasses.field(default=None, repr=False)


def _make_plan_tools(
    event: asyncio.Event,
    data: dict[str, object],
) -> list[Callable[..., object]]:
    """Return the only tool that can end the plan phase."""
    from lauren_ai._tools import tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @tool()
    async def submit_release_plan(summary: str) -> dict[str, object]:
        """Record a concise plan summary and advance to the verify phase.

        Args:
            summary: A short summary of the plan prepared during this phase.
        """
        return record_phase_transition(event, data, outcome="planned", summary=summary)

    return [submit_release_plan]


def _make_verify_tools(
    event: asyncio.Event,
    data: dict[str, object],
) -> list[Callable[..., object]]:
    """Return the pass/block decision tools for the verify phase."""
    from lauren_ai._tools import tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @tool()
    async def release_passed(summary: str) -> dict[str, object]:
        """Record the agent's selected passed outcome after phase work.

        Args:
            summary: A concise summary of work completed in the verify phase.
        """
        return record_phase_transition(event, data, outcome="passed", summary=summary)

    @tool_control
    @tool()
    async def release_blocked(summary: str) -> dict[str, object]:
        """Record the agent's selected blocked outcome after phase work.

        Args:
            summary: A concise summary of the blocker found in the verify phase.
        """
        return record_phase_transition(event, data, outcome="blocked", summary=summary)

    return [release_passed, release_blocked]


class ReleaseCheckRunner(CodePlanRunner):
    """State-machine runner for release_check.

    Subclasses ``CodePlanRunner`` purely to inherit its session wiring and the
    public ``run_phase()`` helper. ``super().run()`` is never called, so none of
    code_plan's own phases execute — this runner owns the whole flow.
    """

    workflow_name = "release_check"

    @property
    def total_phases(self) -> int:
        """Derive progress from the plugin's PhaseSpec declaration."""
        return len(self._phase_names())

    @staticmethod
    def _phase_names() -> tuple[str, ...]:
        return tuple(spec.name for spec in ReleaseCheckWorkflow.phases)

    def _publish_phase(self, ctx: ReleaseContext, state: ReleaseState) -> None:
        """Project the active PhaseSpec through the shared lifecycle helper."""
        phase_name = state.name.lower()
        phase_index = self._phase_names().index(phase_name)
        ctx.phase_attempts[phase_name] = ctx.phase_attempts.get(phase_name, 0) + 1
        publish_phase_annotation(
            self._cfg,
            PhaseAnnotation(
                workflow_name=self.workflow_name,
                phase_name=phase_name,
                phase_index=phase_index,
                total_phases=self.total_phases,
                run_id=ctx.run_id,
                intent=ctx.intent,
                model_id=str(getattr(self, "_model_id", "")),
                phase_iteration=ctx.phase_iteration,
                phase_attempt=ctx.phase_attempts[phase_name],
                plan_version=ctx.plan_version,
            ),
            ctx,
        )

    def _checkpoint_boundary(
        self,
        ctx: ReleaseContext,
        completed_phase: str,
        next_state: ReleaseState,
    ) -> None:
        """Persist the selected next state before another provider turn."""
        next_phase = None if next_state.is_terminal else next_state.name.lower()
        names = self._phase_names()
        next_index = (
            names.index(next_phase) if next_phase is not None else names.index(completed_phase)
        )
        outcome = "failed" if next_state is ReleaseState.FAILED else "completed"
        if next_state.is_terminal and next_state is not ReleaseState.FAILED:
            outcome = "terminal"
        boundary_key = "|".join(
            (
                completed_phase,
                next_phase or "",
                str(next_index),
                str(ctx.phase_iteration),
                outcome,
            )
        )
        if (
            ctx.last_boundary.get("boundary_key") == boundary_key
            and ctx.last_boundary.get("durable") is True
        ):
            return
        ctx.last_boundary = {
            "completed_phase": completed_phase,
            "next_state": next_state.name,
            "next_phase": next_phase,
            "outcome": outcome,
            "plan_version": ctx.plan_version,
            "boundary_key": boundary_key,
            "durable": False,
        }
        if completed_phase not in ctx.completed_phases:
            ctx.completed_phases.append(completed_phase)
        ctx.phase_history.append(dict(ctx.last_boundary))
        try:
            checkpoint_phase_boundary(
                self._cfg,
                ctx,
                completed_phase=completed_phase,
                next_phase=next_phase,
                phase_index=next_index,
                phase_iteration=ctx.phase_iteration,
                outcome=outcome,
            )
        except PhaseBoundaryError:
            raise

    def _reconcile_resume(self, ctx: ReleaseContext) -> None:
        """Resolve the saved cursor before constructing the first resume prompt."""
        resolution = reconcile_phase_cursor(
            self._phase_names(),
            ctx.state.name.lower(),
            completed_phases=ctx.completed_phases,
            terminal_phase="complete",
        )
        if resolution.phase_name == "complete":
            ctx.state = ReleaseState.COMPLETE
        else:
            ctx.state = ReleaseState[resolution.phase_name.upper()]
        if self._cfg.workflow_handle is not None and resolution.reconciled:
            self._cfg.workflow_handle.attach_context(ctx)
            self._cfg.workflow_handle.update_phase(
                resolution.phase_name,
                resolution.phase_index,
                ctx.phase_iteration,
                persist=False,
            )
            self._cfg.workflow_handle.save_checkpoint(reason="resume_reconciled")

    async def run(self, intent: str) -> ReleaseContext:
        """Drive plan → verify → report."""
        from lauren_ai._memory import ShortTermMemory

        handle = self._cfg.workflow_handle
        run_id = handle.run_id if handle is not None else uuid.uuid4().hex
        memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        )
        ctx = ReleaseContext(
            intent=intent,
            run_id=run_id,
            state=ReleaseState.PLAN,
            shared_memory=memory,
        )
        if handle is not None:
            handle.attach_context(ctx)
        state = ctx.state

        while not state.is_terminal:
            ctx.state = state
            ctx.phase_iteration += 1
            completed_phase = state.name.lower()
            self._publish_phase(ctx, state)
            match state:
                case ReleaseState.PLAN:
                    state = await self._plan(ctx, memory)
                case ReleaseState.VERIFY:
                    state = await self._verify(ctx, memory)
                case ReleaseState.REPORT:
                    state = await self._report(ctx, memory)
            ctx.state = state
            self._checkpoint_boundary(ctx, completed_phase, state)
            log.info("release_check → %s", state.name)

        ctx.state = state
        if handle is not None:
            handle.attach_context(ctx)
        return ctx

    async def resume(self, context: object) -> ReleaseContext:
        """Resume the saved state with the session's existing conversation."""
        from lauren_ai._memory import ShortTermMemory

        if not isinstance(context, ReleaseContext):
            raise TypeError("release_check resume requires ReleaseContext")
        memory = (
            self._cfg.session_memory
            if self._cfg.session_memory is not None
            else context.shared_memory
        )
        if memory is None:
            memory = ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())
        context.shared_memory = memory
        self._reconcile_resume(context)
        handle = self._cfg.workflow_handle
        if handle is not None:
            handle.attach_context(context)
        state = context.state
        while not state.is_terminal:
            context.state = state
            context.phase_iteration += 1
            completed_phase = state.name.lower()
            self._publish_phase(context, state)
            match state:
                case ReleaseState.PLAN:
                    state = await self._plan(context, memory)
                case ReleaseState.VERIFY:
                    state = await self._verify(context, memory)
                case ReleaseState.REPORT:
                    state = await self._report(context, memory)
            context.state = state
            self._checkpoint_boundary(context, completed_phase, state)
        context.state = state
        if handle is not None:
            handle.attach_context(context)
        return context

    @staticmethod
    def _phase_index(state: ReleaseState) -> int:
        return {ReleaseState.PLAN: 0, ReleaseState.VERIFY: 1, ReleaseState.REPORT: 2}.get(state, 0)

    async def _plan(self, ctx: ReleaseContext, memory: object) -> ReleaseState:
        """Loop until submit_release_plan fires; return VERIFY or FAILED."""
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            event: asyncio.Event = asyncio.Event()
            data: dict[str, object] = {}
            await self.run_phase(
                intent=ctx.intent,
                text=ctx.intent if attempt == 1 else "Call submit_release_plan(summary) now.",
                stable_system_prompt=CACHE_CONTRACT,
                system_prompt=(
                    "You are in the PLAN phase of release_check. Prepare the checks the "
                    "verification phase must run, then call submit_release_plan(summary). "
                    "The tool records only your bounded summary; it does not check the work. "
                    "Only a successful transition-tool call changes phase; prose such as "
                    "'done' never advances the workflow. Do not run the checks yet."
                ),
                max_turns=10,
                shared_memory=memory,
                tools=_make_plan_tools(event, data),
            )
            if event.is_set():
                plan_summary = data.get("summary")
                if not isinstance(plan_summary, str):
                    ctx.fail_reason = "plan transition omitted its recorded summary"
                    return ReleaseState.FAILED
                ctx.plan = plan_summary
                ctx.artifacts["plan"] = ctx.plan
                return ReleaseState.VERIFY

        ctx.fail_reason = "plan phase never called submit_release_plan()"
        return ReleaseState.FAILED

    async def _verify(self, ctx: ReleaseContext, memory: object) -> ReleaseState:
        """Loop until a verdict tool fires; return REPORT or FAILED."""
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            event: asyncio.Event = asyncio.Event()
            data: dict[str, object] = {}
            await self.run_phase(
                intent=ctx.intent,
                text=(
                    f"Run these checks:\n{ctx.plan}"
                    if attempt == 1
                    else "Call release_passed(summary) or release_blocked(summary) now."
                ),
                stable_system_prompt=CACHE_CONTRACT,
                system_prompt=(
                    "You are in the VERIFY phase of release_check. Run the planned checks "
                    "with the shell tools, then call release_passed(summary) or "
                    "release_blocked(summary). These transition tools only record the "
                    "selected outcome and bounded summary; verification is the work of this "
                    "phase, not the tools. Only a successful call to one of these transition "
                    "tools changes phase; prose never advances the workflow. You MUST call "
                    "one of them."
                ),
                mode="Yolo",  # unlock write / execute tools for this phase
                max_turns=20,
                shared_memory=memory,
                tools=_make_verify_tools(event, data),
            )
            if event.is_set():
                outcome = data.get("outcome")
                summary = data.get("summary")
                if not isinstance(summary, str):
                    ctx.fail_reason = "verify transition omitted its recorded summary"
                    return ReleaseState.FAILED
                if outcome == "passed":
                    ctx.verdict = summary
                elif outcome == "blocked":
                    ctx.blocker = summary
                else:
                    ctx.fail_reason = "verify transition recorded an undeclared outcome"
                    return ReleaseState.FAILED
                ctx.artifacts["verify"] = summary
                return ReleaseState.REPORT

        ctx.fail_reason = "verify phase never reported a verdict"
        return ReleaseState.FAILED

    async def _report(self, ctx: ReleaseContext, memory: object) -> ReleaseState:
        """Single turn; always returns COMPLETE."""
        await self.run_phase(
            intent=ctx.intent,
            text=f"Plan:\n{ctx.plan}\n\nResult: {ctx.verdict or ctx.blocker}",
            stable_system_prompt=CACHE_CONTRACT,
            system_prompt=(
                "You are in the REPORT phase of release_check. Summarise what was checked "
                "and whether the release is clear to ship. No phase-transition tool is "
                "available in this terminal phase; the runner owns completion."
            ),
            max_turns=4,
            shared_memory=memory,
        )
        return ReleaseState.COMPLETE


@dataclasses.dataclass
class ReleaseCheckParams(WorkflowParams):
    """Per-phase model overrides read from [workflows.release_check]."""

    plan_model: str = ""
    verify_model: str = ""
    report_model: str = ""

    def get_phase_models(self) -> dict[str, str]:
        """Map phase name to configured model override."""
        return {
            "plan": self.plan_model,
            "verify": self.verify_model,
            "report": self.report_model,
        }


class ReleaseCheckWorkflow(WorkflowPlugin):
    """Plan the release checks, run them, then report."""

    name = "release_check"
    description = "Plan release checks, run them, then report."
    invocation = WorkflowInvocation(
        when_to_use="Plan and run release checks for a project.",
        returns="The verification results and release report.",
        interactive=True,
    )
    mode_bindings = []  # manual only — invoke with /workflow release_check
    # Optional integrations are explicit metadata.  This example needs none;
    # generated workflows must declare browser/MCP requirements here.
    required_integrations: tuple[str, ...] = ()
    optional_integrations: tuple[str, ...] = ()
    integration_fallbacks: dict[str, str] = {}
    # Declarative metadata for the registry and the TUI phase counter; the runner
    # above is what actually executes, and it follows exactly this graph.
    phases = [
        PhaseSpec(
            name="plan",
            max_turns=10,
            next="verify",
            system_prompt_override=(
                "You are in the PLAN phase of release_check. Call "
                "submit_release_plan(summary); its sole argument is a concise summary, "
                "and the tool only records it. Only a successful transition-tool call "
                "changes phase, never prose."
            ),
        ),
        PhaseSpec(
            name="verify",
            max_turns=20,
            next="report",
            mode_override="Yolo",
            system_prompt_override=(
                "You are in the VERIFY phase of release_check. Run the planned checks, "
                "then call release_passed(summary) or release_blocked(summary). Both "
                "tools have the same summary-only schema and record the fixed outcome; "
                "verification happens in the phase, not in the tools. Only a successful "
                "transition-tool call changes phase, never prose."
            ),
        ),
        PhaseSpec(
            name="report",
            max_turns=4,
            output_schema="free_text",
            system_prompt_override=(
                "You are in the REPORT phase of release_check. No phase-transition tool "
                "is available; the runner owns completion."
            ),
        ),
    ]

    @classmethod
    def resolve_checkpoint_topology(cls, context_payload):
        """Return the same ordered graph used by the runner after restart."""
        del context_payload
        return topology_from_phase_specs(
            cls.name, tuple(cls.phases), topology_version="release_check.v1"
        )

    @classmethod
    def checkpoint_context_to_payload(cls, context: object) -> dict[str, object]:
        """Encode resumable state without duplicating provider memory."""
        if not isinstance(context, ReleaseContext):
            raise TypeError("release_check checkpoint requires ReleaseContext")
        return {
            "intent": context.intent,
            "run_id": context.run_id,
            "plan": context.plan,
            "verdict": context.verdict,
            "blocker": context.blocker,
            "fail_reason": context.fail_reason,
            "artifacts": context.artifacts,
            "state": context.state.name,
            "phase_iteration": context.phase_iteration,
            "plan_version": context.plan_version,
        }

    @classmethod
    def checkpoint_context_from_payload(
        cls,
        payload: dict[str, object],
        memory: object | None = None,
    ) -> ReleaseContext:
        """Restore state and attach the already-open session memory."""
        raw_state = str(payload.get("state", ReleaseState.PLAN.name))
        try:
            state = ReleaseState[raw_state]
        except KeyError as exc:
            raise ValueError(f"unknown release_check state: {raw_state}") from exc
        raw_artifacts = payload.get("artifacts", {})
        artifacts = (
            {str(key): str(value) for key, value in raw_artifacts.items()}
            if isinstance(raw_artifacts, dict)
            else {}
        )
        return ReleaseContext(
            intent=str(payload.get("intent", "")),
            run_id=str(payload.get("run_id", "")),
            plan=str(payload.get("plan", "")),
            verdict=str(payload.get("verdict", "")),
            blocker=str(payload.get("blocker", "")),
            fail_reason=str(payload.get("fail_reason", "")),
            artifacts=artifacts,
            state=state,
            phase_iteration=int(payload.get("phase_iteration", 0)),
            plan_version=str(payload.get("plan_version", "release_check.v1")),
            phase_attempts={
                str(key): int(value) for key, value in payload.get("phase_attempts", {}).items()
            }
            if isinstance(payload.get("phase_attempts", {}), dict)
            else {},
            completed_phases=(
                [str(item) for item in payload.get("completed_phases", [])]
                if isinstance(payload.get("completed_phases", []), list)
                else []
            ),
            phase_history=(
                [dict(item) for item in payload.get("phase_history", []) if isinstance(item, dict)]
                if isinstance(payload.get("phase_history", []), list)
                else []
            ),
            last_boundary=(
                {str(key): item for key, item in payload.get("last_boundary", {}).items()}
                if isinstance(payload.get("last_boundary", {}), dict)
                else {}
            ),
            shared_memory=memory,
        )

    @classmethod
    def build_runner(
        cls,
        config: WorkflowConfig,
        mode_manager: ModeManager | None,
    ) -> ReleaseCheckRunner:
        """Return this workflow's own state-machine runner."""
        return ReleaseCheckRunner(config, mode_manager)

    @classmethod
    def build_params(cls, source: Mapping[str, object]) -> WorkflowParams:
        """Build typed params from [workflows.release_check]."""
        unknown = source.keys() - {"plan_model", "verify_model", "report_model"}
        if unknown:
            raise ValueError(f"Unknown release_check parameters: {sorted(unknown)}")
        return ReleaseCheckParams(
            plan_model=str(source.get("plan_model", "") or ""),
            verify_model=str(source.get("verify_model", "") or ""),
            report_model=str(source.get("report_model", "") or ""),
        )
