"""CreateWorkflow plugin definition and tunable parameters.

Co-located with the state machine and runner that back it, mirroring
``agenthicc.workflows.code_plan.definition``.

The declarative ``phases`` list here is the metadata the TUI and the workflow
registry read (names, order, per-phase prompts, the write-capable mode override,
and the validate → generate rejection edge).  Execution itself is driven by
:class:`~agenthicc.workflows.create_workflow.runner.CreateWorkflowRunner`, whose
state machine follows exactly this graph.

Each phase's ``system_prompt_override`` is the same string the runner sends to
the model: both read :data:`~agenthicc.workflows.create_workflow.prompts.PHASE_PROMPTS`,
so this module holds no prompt text of its own (PRD-273).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agenthicc.tui.runtime.mode_manager import ModeManager
    from agenthicc.workflows.config import WorkflowConfig
    from agenthicc.workflows.create_workflow.runner import CreateWorkflowRunner

from agenthicc.workflows.create_workflow.prompts import PHASE_PROMPTS
from agenthicc.workflows.plugin import PhaseSpec, WorkflowInvocation, WorkflowParams, WorkflowPlugin

#: TOML keys accepted under ``[workflows.create_workflow]``.
_PARAM_FIELDS: tuple[str, ...] = (
    "design_model",
    "generate_model",
    "validate_model",
    "summary_model",
)


@dataclasses.dataclass
class CreateWorkflowParams(WorkflowParams):
    """Tunable parameters for the create_workflow workflow.

    Each field maps to a TOML key under ``[workflows.create_workflow]``.

    Example agenthicc.toml::

        [workflows.create_workflow]
        generate_model = "claude-opus-5"   # strongest model writes the source
        validate_model = ""               # empty → use execution.model
    """

    design_model: str = field(default="")
    generate_model: str = field(default="")
    validate_model: str = field(default="")
    summary_model: str = field(default="")

    def get_phase_models(self) -> dict[str, str]:
        """Map phase name → configured model override (empty = global default)."""
        return {
            "design": self.design_model,
            "generate": self.generate_model,
            "validate": self.validate_model,
            "summarize": self.summary_model,
        }


class CreateWorkflow(WorkflowPlugin):
    """Author a new custom workflow: Design → Generate → Validate → Summary.

    The meta-workflow downstream users invoke to build their own workflows.  One
    agent runs all four phases sharing a single ``ShortTermMemory``, so the phase
    that writes the file already has the finalized design in context.

    Design is read-only. Generation keeps the session's mode and exposes the
    run's scoped writers. Validation imports the generated package in isolation
    before the agent votes, and a rejection loops back to generation.
    """

    name = "create_workflow"
    invocation = WorkflowInvocation(
        when_to_use="Author a reusable workflow for a repeated task.",
        returns="The validated workflow package and its publication receipt.",
        agent_callable=True,
        subagent_eligible=True,
        publishes=("workflow",),
    )
    description = "Design → Generate → Validate → Summary  (author a new custom workflow)"
    mode_bindings: list[str] = []
    phases = [
        PhaseSpec(
            name="design",
            agent_type="auto",
            max_turns=20,
            next="generate",
            on_reject="design",
            max_iterations=20,
            require_plan_finalization=True,
            mode_override=None,
            system_prompt_override=PHASE_PROMPTS["design"],
        ),
        PhaseSpec(
            name="generate",
            agent_type="auto",
            max_turns=20,
            next="validate",
            max_iterations=20,
            require_explicit_completion=True,
            mode_override=None,
            system_prompt_override=PHASE_PROMPTS["generate"],
        ),
        PhaseSpec(
            name="validate",
            agent_type="auto",
            max_turns=20,
            next="summarize",
            on_reject="generate",
            max_iterations=20,
            require_explicit_review=True,
            mode_override=None,
            system_prompt_override=PHASE_PROMPTS["validate"],
        ),
        PhaseSpec(
            name="summarize",
            agent_type="auto",
            max_turns=4,
            output_schema="free_text",
            mode_override=None,
            system_prompt_override=PHASE_PROMPTS["summarize"],
        ),
    ]

    @classmethod
    def build_runner(
        cls,
        config: WorkflowConfig,
        mode_manager: ModeManager | None,
    ) -> CreateWorkflowRunner:
        """Return a CreateWorkflowRunner — uses its own state machine."""
        from agenthicc.workflows.create_workflow.runner import (
            CreateWorkflowRunner,
        )

        return CreateWorkflowRunner(config, mode_manager)

    @classmethod
    def build_params(cls, source: Mapping[str, object]) -> WorkflowParams:
        """Build :class:`CreateWorkflowParams` from *source* (merged TOML/CLI)."""
        values: dict[str, str] = {
            field_name: value
            for field_name in _PARAM_FIELDS
            if isinstance(value := source.get(field_name), str)
        }
        return CreateWorkflowParams(
            design_model=values.get("design_model", ""),
            generate_model=values.get("generate_model", ""),
            validate_model=values.get("validate_model", ""),
            summary_model=values.get("summary_model", ""),
        )
