"""The workflow package create_workflow hands its author to copy (PRD-271).

``show_workflow_template()`` returns :data:`WORKFLOW_TEMPLATE_FILES`: a complete,
known-valid workflow that ships its own state-machine runner, laid out the way
a generated workflow is asked to be laid out. ``runner.py`` is the entry point
and holds the plugin class, the PhaseSpecs and the runner class with ``run()``,
``resume()`` and the dispatch loop. Each phase is a module of its own under
``phases/`` exporting ``PROMPT``, ``make_tools(event, data)``,
``run(runner, ctx, memory)`` and, when the phase has one, ``gate(runner, ctx)``.
A phase module receives the runner as an argument and imports ``state.py``,
never ``runner.py``, so the package has no import cycle.

The mapping is ordered the way the generation prompt tells the author to write
a package: ``state.py``, ``contract.py``, one phase module at a time, then
``runner.py`` last. After an interrupted generation the files on disk are then
whole modules, not a prefix of one.

The sources are raw strings so that each is exactly the file to write.
``tests/unit/test_create_workflow_layout.py`` writes them to a package and
checks that it validates with no warning, runs under the fake-provider smoke
harness, and that no file approaches the size the layout check reports.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

__all__ = [
    "WORKFLOW_TEMPLATE_FILES",
    "WORKFLOW_TEMPLATE_NAME",
]

#: The template workflow's name, and the name of its package directory.
WORKFLOW_TEMPLATE_NAME: Final[str] = "release_check"

# The state enum, the context every phase reads and writes, and its checkpoint codec.
_STATE = r'''"""release_check state: the state enum, the run context and its checkpoint codec.

Phase modules import this file and never ``runner.py``, so the package has no
import cycle.
"""

from __future__ import annotations

import dataclasses
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

#: The phase-plan revision recorded in every annotation and checkpoint.
PLAN_VERSION = "release_check.v1"

#: Bounded retries per phase — never loop forever waiting for a tool call.
MAX_ATTEMPTS = 5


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
    plan_version: str = PLAN_VERSION
    phase_attempts: dict[str, int] = dataclasses.field(default_factory=dict)
    completed_phases: list[str] = dataclasses.field(default_factory=list)
    phase_history: list[dict[str, object]] = dataclasses.field(default_factory=list)
    last_boundary: dict[str, object] = dataclasses.field(default_factory=dict)
    # Session memory is injected by the session and deliberately excluded from
    # the checkpoint payload. The restore hook reattaches the supplied object.
    shared_memory: ShortTermMemory | None = dataclasses.field(default=None, repr=False)


def context_to_payload(context: ReleaseContext) -> dict[str, object]:
    """Encode resumable state without duplicating provider memory."""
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


def _text(payload: dict[str, object], key: str, default: str = "") -> str:
    return str(payload.get(key, default))


def _mapping(payload: dict[str, object], key: str) -> dict[str, object]:
    value = payload.get(key)
    return {str(name): item for name, item in value.items()} if isinstance(value, dict) else {}


def _sequence(payload: dict[str, object], key: str) -> list[object]:
    value = payload.get(key)
    return list(value) if isinstance(value, list) else []


def context_from_payload(
    payload: dict[str, object],
    memory: ShortTermMemory | None = None,
) -> ReleaseContext:
    """Restore state and attach the already-open session memory."""
    raw_state = _text(payload, "state", ReleaseState.PLAN.name)
    try:
        state = ReleaseState[raw_state]
    except KeyError as exc:
        raise ValueError(f"unknown release_check state: {raw_state}") from exc
    iteration = payload.get("phase_iteration", 0)
    return ReleaseContext(
        intent=_text(payload, "intent"),
        run_id=_text(payload, "run_id"),
        plan=_text(payload, "plan"),
        verdict=_text(payload, "verdict"),
        blocker=_text(payload, "blocker"),
        fail_reason=_text(payload, "fail_reason"),
        artifacts={key: str(value) for key, value in _mapping(payload, "artifacts").items()},
        state=state,
        phase_iteration=iteration if isinstance(iteration, int) else 0,
        plan_version=_text(payload, "plan_version", PLAN_VERSION),
        phase_attempts={
            key: value
            for key, value in _mapping(payload, "phase_attempts").items()
            if isinstance(value, int)
        },
        completed_phases=[str(item) for item in _sequence(payload, "completed_phases")],
        phase_history=[
            dict(item) for item in _sequence(payload, "phase_history") if isinstance(item, dict)
        ],
        last_boundary=_mapping(payload, "last_boundary"),
        shared_memory=memory,
    )
'''

# The stable text every phase passes as ``stable_system_prompt``.
_CONTRACT = r'''"""release_check stable text: the cache-stable workflow policy.

Every phase passes ``CACHE_CONTRACT`` to ``run_phase(stable_system_prompt=...)``.
A phase prompt is not stable text: it lives in its phase module with the tools
it names.
"""

from __future__ import annotations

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
'''

# The phase package. It needs a docstring: an empty file fails validation.
_PHASES_PACKAGE = r'''"""release_check phases: one module per phase.

Each module exports ``PROMPT`` and ``run(runner, ctx, memory)``. A phase that
ends on a tool call also exports ``make_tools(event, data)``, and a phase with
a runner-owned check exports ``gate(runner, ctx)``.
"""
'''

# A phase that loops until its one transition tool is called.
_PLAN_PHASE = r'''"""release_check PLAN phase: prepare the checks, then hand over with one tool call."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from agenthicc.workflows.phase_transition import record_phase_transition

from ..contract import CACHE_CONTRACT
from ..state import MAX_ATTEMPTS, ReleaseContext, ReleaseState

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

    from agenthicc.workflows.code_plan.runner import CodePlanRunner

PROMPT = (
    "You are in the PLAN phase of release_check. Prepare the checks the "
    "verification phase must run, then call submit_release_plan(summary). "
    "The tool records only your bounded summary; it does not check the work. "
    "Only a successful transition-tool call changes phase; prose such as "
    "'done' never advances the workflow. Do not run the checks yet."
)

#: Sent instead of the intent when an attempt ended without the tool call.
REMINDER = "Call submit_release_plan(summary) now."


def make_tools(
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


async def run(runner: CodePlanRunner, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
    """Loop until submit_release_plan fires; return VERIFY or FAILED."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        event: asyncio.Event = asyncio.Event()
        data: dict[str, object] = {}
        await runner.run_phase(
            intent=ctx.intent,
            text=ctx.intent if attempt == 1 else REMINDER,
            stable_system_prompt=CACHE_CONTRACT,
            system_prompt=PROMPT,
            max_turns=10,
            shared_memory=memory,
            tools=make_tools(event, data),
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
'''

# A phase with two outcomes and a runner-owned gate.
_VERIFY_PHASE = r'''"""release_check VERIFY phase: run the planned checks, then record the verdict."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from agenthicc.workflows.phase_transition import record_phase_transition

from ..contract import CACHE_CONTRACT
from ..state import MAX_ATTEMPTS, ReleaseContext, ReleaseState

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

    from agenthicc.workflows.code_plan.runner import CodePlanRunner

PROMPT = (
    "You are in the VERIFY phase of release_check. Run the planned checks "
    "with the shell tools, then call release_passed(summary) or "
    "release_blocked(summary). These transition tools only record the "
    "selected outcome and bounded summary; verification is the work of this "
    "phase, not the tools. Only a successful call to one of these transition "
    "tools changes phase; prose never advances the workflow. You MUST call "
    "one of them."
)

#: Sent instead of the plan when an attempt ended without a verdict.
REMINDER = "Call release_passed(summary) or release_blocked(summary) now."


def make_tools(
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


def gate(runner: CodePlanRunner, ctx: ReleaseContext) -> str:
    """Check this phase's recorded result in code; return "" when it holds.

    A transition tool only records what the agent selected. What the workflow
    must be able to rely on is checked here, by the runner, after the tool call
    and before the state advances. A gate is optional: PLAN and REPORT have none.
    """
    del runner  # this gate reads only the context; another may use the session
    if ctx.verdict and not ctx.plan:
        return "a passed verdict was recorded without a plan to check it against"
    return ""


async def run(runner: CodePlanRunner, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
    """Loop until a verdict tool fires; return REPORT or FAILED."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        event: asyncio.Event = asyncio.Event()
        data: dict[str, object] = {}
        await runner.run_phase(
            intent=ctx.intent,
            text=f"Run these checks:\n{ctx.plan}" if attempt == 1 else REMINDER,
            stable_system_prompt=CACHE_CONTRACT,
            system_prompt=PROMPT,
            mode="Yolo",  # unlock write / execute tools for this phase
            max_turns=20,
            shared_memory=memory,
            tools=make_tools(event, data),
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
            refusal = gate(runner, ctx)
            if refusal:
                ctx.fail_reason = refusal
                return ReleaseState.FAILED
            ctx.artifacts["verify"] = summary
            return ReleaseState.REPORT

    ctx.fail_reason = "verify phase never reported a verdict"
    return ReleaseState.FAILED
'''

# A terminal phase: one turn, no transition tool.
_REPORT_PHASE = r'''"""release_check REPORT phase: one closing turn; the runner owns completion."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..contract import CACHE_CONTRACT
from ..state import ReleaseContext, ReleaseState

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

    from agenthicc.workflows.code_plan.runner import CodePlanRunner

PROMPT = (
    "You are in the REPORT phase of release_check. Summarise what was checked "
    "and whether the release is clear to ship. No phase-transition tool is "
    "available in this terminal phase; the runner owns completion."
)


async def run(runner: CodePlanRunner, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
    """Single turn; always returns COMPLETE."""
    await runner.run_phase(
        intent=ctx.intent,
        text=f"Plan:\n{ctx.plan}\n\nResult: {ctx.verdict or ctx.blocker}",
        stable_system_prompt=CACHE_CONTRACT,
        system_prompt=PROMPT,
        max_turns=4,
        shared_memory=memory,
    )
    return ReleaseState.COMPLETE
'''

# The entry point, written last: plugin class, PhaseSpecs and the dispatch loop.
_RUNNER = r'''"""release_check — plan, verify, then report (example custom-runner workflow).

This is the package layout to copy. ``runner.py`` is the entry point and holds
only what the loader and the checkpoint machinery look for here: the plugin
class with its PhaseSpecs, and the runner class with ``run()``, ``resume()``
and the dispatch loop. Everything that belongs to one phase lives in that
phase's module::

    runner.py          this file
    state.py           state enum, context dataclass, checkpoint codec
    contract.py        CACHE_CONTRACT, the stable workflow policy
    phases/plan.py     PROMPT, make_tools(event, data), run(runner, ctx, memory)
    phases/verify.py   the same, plus gate(runner, ctx)
    phases/report.py   PROMPT and run(runner, ctx, memory)

A transition happens only because a phase tool was called. Each transition tool
accepts only ``summary: str``, records its fixed outcome and bounded summary
through ``record_phase_transition()``, and performs no work verification.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING

from agenthicc.workflows.checkpoint import topology_from_phase_specs
from agenthicc.workflows.code_plan.runner import CodePlanRunner
from agenthicc.workflows.phase_lifecycle import (
    PhaseAnnotation,
    PhaseBoundaryError,
    checkpoint_phase_boundary,
    publish_phase_annotation,
    reconcile_phase_cursor,
)
from agenthicc.workflows.plugin import PhaseSpec, WorkflowInvocation, WorkflowParams, WorkflowPlugin

from .phases import plan, report, verify
from .state import (
    PLAN_VERSION,
    ReleaseContext,
    ReleaseState,
    context_from_payload,
    context_to_payload,
)

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

    from agenthicc.tui.runtime.mode_manager import ModeManager
    from agenthicc.workflows.checkpoint import WorkflowCheckpointTopology
    from agenthicc.workflows.config import WorkflowConfig

log = logging.getLogger(__name__)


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
        next_index = names.index(next_phase if next_phase is not None else completed_phase)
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
            raise  # the framework failure finalizer owns recovery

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

    def _session_memory(self, saved: ShortTermMemory | None = None) -> ShortTermMemory:
        """Return the session's memory; create one only when none was supplied."""
        from lauren_ai._memory import ShortTermMemory

        if self._cfg.session_memory is not None:
            return self._cfg.session_memory
        if saved is not None:
            return saved
        return ShortTermMemory(max_tokens=self._cfg.cfg.execution.effective_usable_budget())

    async def run(self, intent: str) -> ReleaseContext:
        """Drive plan → verify → report."""
        handle = self._cfg.workflow_handle
        ctx = ReleaseContext(
            intent=intent,
            run_id=handle.run_id if handle is not None else uuid.uuid4().hex,
            state=ReleaseState.PLAN,
            shared_memory=self._session_memory(),
        )
        return await self._drive(ctx)

    async def resume(self, context: object) -> ReleaseContext:
        """Resume the saved state with the session's existing conversation."""
        if not isinstance(context, ReleaseContext):
            raise TypeError("release_check resume requires ReleaseContext")
        context.shared_memory = self._session_memory(context.shared_memory)
        self._reconcile_resume(context)
        return await self._drive(context)

    async def _drive(self, ctx: ReleaseContext) -> ReleaseContext:
        """The one dispatch loop: run() and resume() both enter it."""
        memory = self._session_memory(ctx.shared_memory)
        handle = self._cfg.workflow_handle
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

    # One method per state. Each delegates to its phase module, which receives
    # this runner as an argument and never imports runner.py.

    async def _plan(self, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
        return await plan.run(self, ctx, memory)

    async def _verify(self, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
        return await verify.run(self, ctx, memory)

    async def _report(self, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
        return await report.run(self, ctx, memory)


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
    # Declarative metadata for the registry and the TUI phase counter; the
    # runner above executes exactly this graph. Each prompt is the one its
    # phase module sends, so the declared prompt and the sent prompt agree.
    phases = [
        PhaseSpec(
            name="plan",
            max_turns=10,
            next="verify",
            system_prompt_override=plan.PROMPT,
        ),
        PhaseSpec(
            name="verify",
            max_turns=20,
            next="report",
            mode_override="Yolo",
            system_prompt_override=verify.PROMPT,
        ),
        PhaseSpec(
            name="report",
            max_turns=4,
            output_schema="free_text",
            system_prompt_override=report.PROMPT,
        ),
    ]

    @classmethod
    def resolve_checkpoint_topology(
        cls, context_payload: Mapping[str, object]
    ) -> WorkflowCheckpointTopology:
        """Return the same ordered graph used by the runner after restart."""
        del context_payload
        return topology_from_phase_specs(cls.name, tuple(cls.phases), topology_version=PLAN_VERSION)

    @classmethod
    def checkpoint_context_to_payload(cls, context: object) -> dict[str, object]:
        """Encode resumable state; the codec itself lives in state.py."""
        if not isinstance(context, ReleaseContext):
            raise TypeError("release_check checkpoint requires ReleaseContext")
        return context_to_payload(context)

    @classmethod
    def checkpoint_context_from_payload(
        cls,
        payload: dict[str, object],
        memory: ShortTermMemory | None = None,
    ) -> ReleaseContext:
        """Restore state and attach the already-open session memory."""
        return context_from_payload(payload, memory)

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
'''

#: Package-relative path → source, in the order the files are written.
WORKFLOW_TEMPLATE_FILES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "state.py": _STATE,
        "contract.py": _CONTRACT,
        "phases/__init__.py": _PHASES_PACKAGE,
        "phases/plan.py": _PLAN_PHASE,
        "phases/verify.py": _VERIFY_PHASE,
        "phases/report.py": _REPORT_PHASE,
        "runner.py": _RUNNER,
    }
)
