"""State, phase order and checkpoint codec of the ``mobile_friendly`` workflow."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

__all__ = [
    "AUDIT_EXCLUDED",
    "PHASES",
    "PLAN_VERSION",
    "MobileContext",
    "MobileState",
    "active_phases",
    "decode_context",
    "encode_context",
]

PLAN_VERSION = "mobile_friendly.v1"

#: Every phase, in the order an implementing run visits them.
PHASES: tuple[str, ...] = (
    "reconnaissance",
    "application_interrogation",
    "findings_preservation",
    "gap_analysis",
    "enhancement_proposal",
    "design_research",
    "mobile_architecture",
    "implementation_plan",
    "scope_approval",
    "implementation",
    "responsive_testing",
    "refinement_verification",
    "final_report",
)

#: The phases an audit-only run never enters: nothing is changed, so nothing is
#: approved, implemented, tested or re-verified.
AUDIT_EXCLUDED = frozenset(
    {"scope_approval", "implementation", "responsive_testing", "refinement_verification"}
)


class MobileState(Enum):
    RECONNAISSANCE = auto()
    APPLICATION_INTERROGATION = auto()
    FINDINGS_PRESERVATION = auto()
    GAP_ANALYSIS = auto()
    ENHANCEMENT_PROPOSAL = auto()
    DESIGN_RESEARCH = auto()
    MOBILE_ARCHITECTURE = auto()
    IMPLEMENTATION_PLAN = auto()
    SCOPE_APPROVAL = auto()
    IMPLEMENTATION = auto()
    RESPONSIVE_TESTING = auto()
    REFINEMENT_VERIFICATION = auto()
    FINAL_REPORT = auto()
    COMPLETE = auto()

    @property
    def is_terminal(self) -> bool:
        return self is MobileState.COMPLETE

    @property
    def phase_name(self) -> str:
        return self.name.lower()


@dataclasses.dataclass
class MobileContext:
    """One run's state: its goal, its cursor and what each phase recorded."""

    intent: str
    scope: str
    audit_only: bool
    run_id: str
    state: MobileState = MobileState.RECONNAISSANCE
    phase_iteration: int = 0
    phase_attempts: dict[str, int] = dataclasses.field(default_factory=dict)
    phase_outputs: dict[str, str] = dataclasses.field(default_factory=dict)
    artifacts: dict[str, str] = dataclasses.field(default_factory=dict)
    finding_ids: list[str] = dataclasses.field(default_factory=list)
    enhancement_ids: list[str] = dataclasses.field(default_factory=list)
    acceptance_criteria: list[str] = dataclasses.field(default_factory=list)
    test_results: dict[str, str] = dataclasses.field(default_factory=dict)
    completed_phases: list[str] = dataclasses.field(default_factory=list)
    phase_history: list[dict[str, str]] = dataclasses.field(default_factory=list)
    selected_phase_names: list[str] = dataclasses.field(default_factory=list)
    profile: str = "audit"
    plan_version: str = PLAN_VERSION
    failure_reason: str = ""
    shared_memory: ShortTermMemory | None = dataclasses.field(default=None, repr=False)


def active_phases(selected: tuple[str, ...] | list[str], audit_only: bool) -> tuple[str, ...]:
    """The phases a run visits: *selected* (all, when empty), less the audit exclusions."""
    names = tuple(selected) or PHASES
    return tuple(name for name in names if not audit_only or name not in AUDIT_EXCLUDED)


def encode_context(context: object) -> dict[str, object]:
    """The checkpoint payload of *context*: plain JSON values, never the memory."""
    if not isinstance(context, MobileContext):
        raise TypeError("expected MobileContext")
    return {
        "schema_version": 1,
        "intent": context.intent,
        "scope": context.scope,
        "audit_only": context.audit_only,
        "run_id": context.run_id,
        "state": context.state.name,
        "phase_iteration": context.phase_iteration,
        "phase_attempts": context.phase_attempts,
        "phase_outputs": context.phase_outputs,
        "artifacts": context.artifacts,
        "finding_ids": context.finding_ids,
        "enhancement_ids": context.enhancement_ids,
        "acceptance_criteria": context.acceptance_criteria,
        "test_results": context.test_results,
        "completed_phases": context.completed_phases,
        "phase_history": context.phase_history,
        "selected_phase_names": context.selected_phase_names,
        "profile": context.profile,
        "plan_version": context.plan_version,
        "failure_reason": context.failure_reason,
    }


def _string_map(payload: Mapping[str, object], key: str) -> dict[str, str]:
    value = payload.get(key, {})
    if not isinstance(value, Mapping):
        raise ValueError(f"checkpoint {key} must be a mapping")
    return {str(k): str(v) for k, v in value.items()}


def _strings(payload: Mapping[str, object], key: str, fallback: tuple[str, ...] = ()) -> list[str]:
    value = payload.get(key, fallback)
    if not isinstance(value, (tuple, list)) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"checkpoint {key} must be a string list")
    return list(value)


def _integer(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"checkpoint {key} must be an integer")
    return value


def decode_context(payload: Mapping[str, object], memory: object | None = None) -> MobileContext:
    """The context a checkpoint *payload* describes, bound to the session's *memory*."""
    from lauren_ai._memory import ShortTermMemory

    history = payload.get("phase_history", [])
    if not isinstance(history, list) or not all(isinstance(row, Mapping) for row in history):
        raise ValueError("checkpoint phase_history is invalid")
    state_name = str(payload.get("state", "RECONNAISSANCE"))
    try:
        state = MobileState[state_name]
    except KeyError:
        raise ValueError(
            f"checkpoint state {state_name!r} is not a mobile_friendly phase"
        ) from None
    audit = payload.get("audit_only", False)
    if not isinstance(audit, bool):
        raise ValueError("checkpoint audit_only must be boolean")
    return MobileContext(
        intent=str(payload.get("intent", "")),
        scope=str(payload.get("scope", "entire application")),
        audit_only=audit,
        run_id=str(payload.get("run_id", "")),
        state=state,
        phase_iteration=_integer(payload, "phase_iteration"),
        phase_attempts={k: int(v) for k, v in _string_map(payload, "phase_attempts").items()},
        phase_outputs=_string_map(payload, "phase_outputs"),
        artifacts=_string_map(payload, "artifacts"),
        finding_ids=_strings(payload, "finding_ids"),
        enhancement_ids=_strings(payload, "enhancement_ids"),
        acceptance_criteria=_strings(payload, "acceptance_criteria"),
        test_results=_string_map(payload, "test_results"),
        completed_phases=_strings(payload, "completed_phases"),
        phase_history=[{str(k): str(v) for k, v in row.items()} for row in history],
        selected_phase_names=_strings(payload, "selected_phase_names", PHASES),
        profile=str(payload.get("profile", "default")),
        plan_version=str(payload.get("plan_version", PLAN_VERSION)),
        failure_reason=str(payload.get("failure_reason", "")),
        shared_memory=memory if isinstance(memory, ShortTermMemory) else None,
    )
