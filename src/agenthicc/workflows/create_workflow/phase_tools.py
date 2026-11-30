"""Phase-transition tools injected into create_workflow agent turns.

Every create_workflow phase advances **only** when the agent calls one of these
``@tool()``-decorated closures; the runner observes the shared ``asyncio.Event``
and data dict *after* the turn returns, so a transition can never be inferred
from the agent's prose.  This mirrors the tool-driven handoffs in
``code_plan.phase_tools``.

Usage (inside ``CreateWorkflowRunner._design`` and friends)::

    design_event = asyncio.Event()
    design_data: dict[str, object] = {}
    tools += make_design_tools(design_event, design_data, ctx.phase_plan, exit_event)
    await self._run_turn(..., tools=tools, ...)
    if design_event.is_set():
        approved_design = design_data["design"]
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from agenthicc.workflows.create_workflow.plan import PlanError

if TYPE_CHECKING:
    from agenthicc.workflows.create_workflow.authoring import AuthoringLease
    from agenthicc.workflows.create_workflow.plan import PhasePlan, PlanReceipt

# A workflow name must be a python-module-safe slug so the generated package
# can live at ``.agenthicc/workflows/<name>/`` and be importable by the loader.
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _transition_failure(error: str, fix: str, **extra: object) -> dict[str, object]:
    """Return an actionable failure result for a rejected phase handoff."""
    return {
        "ok": False,
        "error": error,
        "fix": fix,
        "message": f"{error} Fix: {fix}",
        **extra,
    }


def validate_workflow_name(name: object) -> str | None:
    """Return an error string when *name* is not a valid workflow slug, else ``None``."""
    if not isinstance(name, str) or not name.strip():
        return "workflow_name must be a non-empty string"
    if not _NAME_RE.match(name.strip()):
        return (
            "workflow_name must be a lower_snake_case identifier "
            "(letters, digits and underscores, starting with a letter)"
        )
    return None


def make_design_tools(
    design_event: asyncio.Event,
    design_data: dict[str, object],
    plan: PhasePlan,
    exit_event: asyncio.Event | None = None,
) -> list[Callable[..., object]]:
    """Build the design tools: the phase-plan editors and the design handoff.

    *plan* is the run's own :class:`PhasePlan` (``ctx.phase_plan``): every edit
    changes it in place, so it is in the next checkpoint (PRD-272).
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control

    def _edit(action: Callable[[], PlanReceipt]) -> dict[str, object]:
        try:
            receipt = action()
        except PlanError as exc:
            return _transition_failure(exc.error, exc.fix)
        defects = plan.defects()
        return {
            "ok": True,
            "operation": receipt.operation,
            "phase": receipt.phase,
            "revision": receipt.revision,
            "detail": receipt.detail,
            "open_defects": defects,
            "plan": plan.render(),
        }

    @tool_control
    @_tool()
    async def add_phase(
        name: str,
        objective: str,
        role: str = "auto",
        mode: str = "",
        max_turns: int = 20,
        after: str = "",
        gate: bool = False,
        notes: str = "",
    ) -> dict[str, object]:
        """Create one phase of the workflow being designed.

        The phase will be written to phases/<name>.py. The first phase in the plan
        is the start phase.

        Args:
            name: lower_snake_case phase name, unique in the plan.
            objective: What the phase's agent must accomplish.
            role: One of planner, executor, reviewer, explorer, verifier, human, custom, auto.
            mode: Safe, Plan or Yolo, or empty to keep the session's mode.
            max_turns: Turn limit for the phase, 1 through 200.
            after: Place the phase after this existing phase; empty appends it.
            gate: True when a runner-owned gate verifies the phase's result.
            notes: Free-text design notes for this phase.
        """
        return _edit(
            lambda: plan.add_phase(
                name,
                objective,
                role=role,
                mode=mode,
                max_turns=max_turns,
                after=after,
                gate=gate,
                notes=notes,
            )
        )

    @tool_control
    @_tool()
    async def update_phase(
        name: str,
        objective: str = "",
        role: str = "",
        mode: str | None = None,
        max_turns: int = 0,
        gate: bool | None = None,
        notes: str | None = None,
    ) -> dict[str, object]:
        """Change fields of one phase; a field you omit keeps its value.

        Args:
            name: The phase to change.
            objective: The new objective, or empty to keep it.
            role: The new role, or empty to keep it.
            mode: The new mode (Safe, Plan, Yolo, or empty for the session's), or omit.
            max_turns: The new turn limit, or 0 to keep it.
            gate: Whether a runner-owned gate verifies the phase, or omit.
            notes: The new notes, or omit.
        """
        return _edit(
            lambda: plan.update_phase(
                name,
                objective=objective,
                role=role,
                mode=mode,
                max_turns=max_turns,
                gate=gate,
                notes=notes,
            )
        )

    @tool_control
    @_tool()
    async def remove_phase(name: str, reason: str) -> dict[str, object]:
        """Delete a phase and every transition that led to it.

        Args:
            name: The phase to delete.
            reason: Why the phase is not needed.
        """
        return _edit(lambda: plan.remove_phase(name, reason))

    @tool_control
    @_tool()
    async def set_transition(phase: str, outcome: str, target: str) -> dict[str, object]:
        """Add one outcome of a phase, or change where it leads.

        Each outcome becomes one transition tool of the phase's agent.

        Args:
            phase: The phase whose agent reports the outcome.
            outcome: lower_snake_case outcome name, such as approved or needs_work.
            target: The phase the workflow enters next.
        """
        return _edit(lambda: plan.set_transition(phase, outcome, target))

    @tool_control
    @_tool()
    async def remove_transition(phase: str, outcome: str) -> dict[str, object]:
        """Delete one outcome of a phase.

        Args:
            phase: The phase that has the outcome.
            outcome: The outcome to delete.
        """
        return _edit(lambda: plan.remove_transition(phase, outcome))

    @tool_control
    @_tool()
    async def show_phase_plan() -> dict[str, object]:
        """Read the current phase plan and the defects that block finalize_design."""
        return {"ok": True, "plan": plan.render(), "open_defects": plan.defects()}

    @tool_control
    @_tool()
    async def finalize_design(summary: str, workflow_name: str) -> dict[str, object]:
        """Accept the phase plan and hand off to the generation phase.

        Refused while the plan has an unknown transition target, no start phase,
        an unreachable phase or no ending phase; the result names each defect.

        Args:
            summary: The design in prose: purpose, runner pattern, tools, gates.
            workflow_name: The lower_snake_case name for the new workflow.
        """
        if not isinstance(summary, str) or not summary.strip():
            return _transition_failure(
                "The design transition was rejected: the design summary must be non-empty.",
                "Describe the design in prose, then call "
                "finalize_design(summary, workflow_name) again.",
            )
        name_error = validate_workflow_name(workflow_name)
        if name_error is not None:
            return _transition_failure(
                f"The design transition was rejected: {name_error}.",
                "Provide a valid lower_snake_case workflow_name and call "
                "finalize_design(summary, workflow_name) again.",
            )
        try:
            design = plan.finalize(summary)
        except PlanError as exc:
            return _transition_failure(f"The design transition was rejected: {exc.error}", exc.fix)
        design_data["design"] = design
        design_data["workflow_name"] = workflow_name.strip()
        design_event.set()
        return {
            "ok": True,
            "message": (
                "Design finalized and handed to the generation phase. Your role in the "
                "design phase is now complete — do not call any more tools and do not "
                "begin writing files. Write a single short acknowledgment (one or two "
                "sentences), then stop. The system will automatically start the "
                "generation phase."
            ),
        }

    tools: list[Callable[..., object]] = [
        add_phase,
        update_phase,
        remove_phase,
        set_transition,
        remove_transition,
        show_phase_plan,
        finalize_design,
    ]

    if exit_event is not None:
        _exit_event = exit_event

        @tool_control
        @_tool()
        async def exit_create_workflow(suggestion: str) -> dict[str, object]:
            """Exit the create_workflow workflow without authoring anything.

            Call this when the user's request is not actually about creating a new
            workflow — for example a question, an explanation request, or a task an
            existing workflow already covers.  Provide a short suggestion telling
            the user what to do instead, then write a brief conversational reply.

            Do NOT call this if the user genuinely wants a new custom workflow —
            that is exactly what this workflow is for.

            Args:
                suggestion: A brief message telling the user what to do instead.
            """
            _exit_event.set()
            design_data["suggestion"] = suggestion.strip() if isinstance(suggestion, str) else ""
            return {"accepted": True}

        tools.append(exit_create_workflow)

    return tools


def make_generation_tools(
    generate_event: asyncio.Event,
    generate_data: dict[str, object],
    lease: AuthoringLease,
) -> list[Callable[..., object]]:
    """Return a runner-bound completion signal for the exact pending package."""
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control
    from agenthicc.workflows.create_workflow.authoring import AuthoringError, scan_package

    @tool_control
    @_tool()
    async def mark_generation_complete(summary: str) -> dict[str, object]:
        """Signal completion after the canonical package contains runner.py.

        The runner derives and verifies the only package path. The model cannot
        select or redirect the generation, validation, or checkpoint target.

        Args:
            summary: Bounded description of the workflow package that was written.
        """
        if not isinstance(summary, str) or not summary.strip() or len(summary.strip()) > 4000:
            return _transition_failure(
                "The generation transition was rejected: completion summary must contain 1-4000 characters.",
                "Finish writing the package and call mark_generation_complete(summary) with a concise summary.",
            )
        try:
            manifest = await asyncio.to_thread(scan_package, lease)
        except (AuthoringError, OSError, ValueError) as exc:
            return _transition_failure(
                f"The canonical workflow package is incomplete or unsafe: {type(exc).__name__}: {exc}",
                "Write the complete package under the provided canonical workflow target, then retry.",
            )
        generate_data["summary"] = summary.strip()
        generate_data["manifest"] = manifest
        generate_event.set()
        return {
            "ok": True,
            "message": (
                "Canonical package verified and handed to validation. Write one short confirmation "
                "and stop; do not edit the package after this transition."
            ),
        }

    return [mark_generation_complete]


def make_validation_tools(
    validate_event: asyncio.Event,
    validate_data: dict[str, object],
) -> list[Callable[..., object]]:
    """Return ``[approve_workflow, reject_workflow]``.

    The agent calls one of these to signal its decision after reading the
    deterministic validation report.  ``validate_data`` captures
    ``{"action": "approve"|"reject", "summary": str, "reason": str}``.  The runner
    additionally overrides an ``approve`` when deterministic validation failed, so
    a broken workflow can never be accepted.
    """
    from lauren_ai._tools import tool as _tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @_tool()
    async def approve_workflow(summary: str) -> dict[str, object]:
        """Signal that the generated workflow is correct and ready to finish.

        Call this when the deterministic validation report lists nothing unloadable
        and the workflow's phases and prompts match the approved design. Warnings are
        advice: you may approve over them, and the runner records the ones you accepted.

        Do NOT call this if the report lists an unloadable finding or a warning you
        judge serious enough to fix now — call reject_workflow instead.

        Args:
            summary: One or two sentences describing what you verified.
        """
        if not isinstance(summary, str) or not summary.strip():
            return _transition_failure(
                "The validation transition was rejected: approval summary must be non-empty.",
                "Describe the verification evidence and call approve_workflow(summary) again.",
            )
        validate_data["action"] = "approve"
        validate_data["summary"] = summary.strip()
        validate_event.set()
        return {
            "ok": True,
            "message": (
                "Workflow approved. Transitioning to the summary phase. Write one sentence "
                "confirming the approval and stop."
            ),
        }

    @tool_control
    @_tool()
    async def reject_workflow(reason: str) -> dict[str, object]:
        """Signal that the generated workflow has problems that must be fixed.

        Call this when the validation report shows errors, or the file does not
        match the approved design.  The generation phase runs again to fix it.

        Do NOT call this if the workflow is correct — call approve_workflow instead.

        Args:
            reason: One or two sentences describing exactly what must be fixed.
        """
        if not isinstance(reason, str) or not reason.strip():
            return _transition_failure(
                "The validation rejection was rejected: a non-empty reason is required.",
                "Describe the concrete issue that must be fixed and call "
                "reject_workflow(reason) again.",
            )
        validate_data["action"] = "reject"
        validate_data["reason"] = reason.strip()
        validate_event.set()
        return {
            "ok": True,
            "message": (
                "Workflow rejected. Transitioning back to the generation phase. Write one "
                "sentence summarising the issue and stop."
            ),
        }

    return [approve_workflow, reject_workflow]
