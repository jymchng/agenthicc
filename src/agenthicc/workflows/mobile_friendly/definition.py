"""The ``mobile_friendly`` workflow plugin: phases, parameters and checkpoint contract."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import TYPE_CHECKING

from agenthicc.workflows.checkpoint import WorkflowCheckpointTopology
from agenthicc.workflows.mobile_friendly.prompts import PROMPTS
from agenthicc.workflows.mobile_friendly.state import (
    AUDIT_EXCLUDED,
    PHASES,
    PLAN_VERSION,
    MobileContext,
    active_phases,
    decode_context,
    encode_context,
)
from agenthicc.workflows.plugin import (
    PhaseSpec,
    WorkflowInvocation,
    WorkflowParams,
    WorkflowPlugin,
)

if TYPE_CHECKING:
    from agenthicc.tui.runtime.mode_manager import ModeManager
    from agenthicc.workflows.config import WorkflowConfig
    from agenthicc.workflows.mobile_friendly.runner import MobileFriendlyRunner

__all__ = ["MobileFriendlyParams", "MobileFriendlyWorkflow", "phase_pairs"]

#: The transition tools each phase offers, as (tool name, fixed outcome). The model
#: supplies only a summary; the outcome belongs to the tool.
_TRANSITIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "reconnaissance": (("reconnaissance_recorded", "recorded"),),
    "application_interrogation": (("interrogation_recorded", "recorded"),),
    "findings_preservation": (("findings_preserved", "preserved"),),
    "gap_analysis": (("gaps_prioritized", "prioritized"),),
    "enhancement_proposal": (("proposal_recorded", "proposed"),),
    "design_research": (("research_recorded", "researched"),),
    "mobile_architecture": (("architecture_recorded", "specified"),),
    "implementation_plan": (
        ("audit_plan_ready", "audit_ready"),
        ("plan_ready_for_approval", "approval_ready"),
    ),
    "scope_approval": (
        ("approve_scope", "approved"),
        ("request_plan_changes", "changes_requested"),
    ),
    "implementation": (("implementation_recorded", "implemented"),),
    "responsive_testing": (("tests_recorded", "tested"),),
    "refinement_verification": (
        ("verification_passed", "verified"),
        ("request_refinement", "refinement_requested"),
    ),
    "final_report": (("report_recorded", "reported"),),
}


def phase_pairs(phase: str) -> tuple[tuple[str, str], ...]:
    """The (tool name, outcome) transitions *phase* offers."""
    return _TRANSITIONS[phase]


def _brief(phase: str) -> str:
    tools = ", ".join(f"{name}(summary)" for name, _ in _TRANSITIONS[phase])
    return (
        f"{PROMPTS[phase]} Available transition tool(s): {tools}. "
        "Only a successful transition-tool call changes phase; prose never advances."
    )


#: (phase, max turns, next, on reject, role)
_GRAPH: tuple[tuple[str, int, str | None, str | None, str], ...] = (
    ("reconnaissance", 18, "application_interrogation", None, "explorer"),
    ("application_interrogation", 24, "findings_preservation", None, "explorer"),
    ("findings_preservation", 12, "gap_analysis", None, "planner"),
    ("gap_analysis", 12, "enhancement_proposal", None, "planner"),
    ("enhancement_proposal", 14, "design_research", None, "planner"),
    ("design_research", 18, "mobile_architecture", None, "explorer"),
    ("mobile_architecture", 14, "implementation_plan", None, "planner"),
    ("implementation_plan", 16, "scope_approval", None, "planner"),
    ("scope_approval", 4, "implementation", "implementation_plan", "human"),
    ("implementation", 24, "responsive_testing", None, "executor"),
    ("responsive_testing", 24, "refinement_verification", None, "verifier"),
    ("refinement_verification", 18, "final_report", "implementation", "reviewer"),
    ("final_report", 12, None, None, "planner"),
)

#: Where an audit-only run goes instead of an excluded phase.
_AUDIT_NEXT = {"implementation_plan": "final_report"}


@dataclasses.dataclass
class MobileFriendlyParams(WorkflowParams):
    scope: str = "entire application"
    audit_only: bool = False


class MobileFriendlyWorkflow(WorkflowPlugin):
    name = "mobile_friendly"
    description = "Evidence-led mobile experience audit and enhancement."
    invocation = WorkflowInvocation(
        when_to_use="Audit or improve an existing web application's mobile experience.",
        returns="A resumable evidence-backed audit and, unless audit-only, verified improvements.",
        interactive=True,
        agent_callable=False,
    )
    mode_bindings: list[str] = []
    required_integrations: tuple[str, ...] = ()
    optional_integrations: tuple[str, ...] = ()
    integration_fallbacks: dict[str, str] = {}
    required_startup_phases: tuple[str, ...] = ()
    phases = [
        PhaseSpec(
            name=name,
            max_turns=turns,
            next=next_phase,
            on_reject=reject,
            agent_type=role,
            system_prompt_override=_brief(name),
        )
        for name, turns, next_phase, reject, role in _GRAPH
    ]

    @classmethod
    def build_runner(
        cls, config: WorkflowConfig, mode_manager: ModeManager | None
    ) -> MobileFriendlyRunner:
        from agenthicc.workflows.mobile_friendly.runner import MobileFriendlyRunner

        return MobileFriendlyRunner(config, mode_manager)

    @classmethod
    def build_params(cls, source: Mapping[str, object]) -> MobileFriendlyParams:
        unknown = set(source) - {"scope", "audit_only"}
        if unknown:
            raise ValueError(f"unknown mobile_friendly parameters: {sorted(unknown)}")
        scope = source.get("scope", "entire application")
        audit = source.get("audit_only", False)
        if not isinstance(scope, str) or not scope.strip() or not isinstance(audit, bool):
            raise ValueError("scope must be nonempty text and audit_only must be boolean")
        return MobileFriendlyParams(scope=scope.strip(), audit_only=audit)

    @classmethod
    def resolve_checkpoint_topology(
        cls, context_payload: Mapping[str, object]
    ) -> WorkflowCheckpointTopology:
        """The graph a checkpoint's run follows: every phase, or the audit-only subset."""
        selected = context_payload.get("selected_phase_names", PHASES)
        audit = context_payload.get("audit_only", False)
        if not isinstance(selected, (tuple, list)) or not isinstance(audit, bool):
            raise ValueError("invalid mobile_friendly topology fields")
        names = active_phases([str(name) for name in selected], audit)
        edges = {name: (next_phase, reject) for name, _, next_phase, reject, _ in _GRAPH}
        next_edges: list[str | None] = []
        reject_edges: list[str | None] = []
        for name in names:
            next_phase, reject = edges[name]
            if audit:
                next_phase = _AUDIT_NEXT.get(name, next_phase)
                reject = None if reject in AUDIT_EXCLUDED else reject
            next_edges.append(next_phase)
            reject_edges.append(reject)
        return WorkflowCheckpointTopology(
            workflow_name=cls.name,
            topology_version=PLAN_VERSION,
            profile="audit" if audit else "implementation",
            phase_names=names,
            next_phases=tuple(next_edges),
            reject_phases=tuple(reject_edges),
        )

    @classmethod
    def checkpoint_context_to_payload(cls, context: object) -> dict[str, object] | None:
        if not isinstance(context, MobileContext):
            return None
        return encode_context(context)

    @classmethod
    def checkpoint_context_from_payload(
        cls, payload: dict[str, object], memory: object | None = None
    ) -> MobileContext | None:
        return decode_context(payload, memory)
