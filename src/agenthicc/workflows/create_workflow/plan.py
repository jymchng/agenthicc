"""The structured phase plan the design phase builds (PRD-272, Part A).

The design used to be one prose string. It is now a small durable record the
author edits with tools in the style of ``goal_flow``'s receipts: phases are
added, updated and removed by name, every edit commits a receipt with a new
revision, and ``finalize_design`` is refused while the plan has a defect. The
runtime can then name the files it expects (``phases/<name>.py``), compare the
generated plugin's phases and edges with the plan, and attribute a finding to
one phase.

The plan lives on :class:`~agenthicc.workflows.create_workflow.state.CreateWorkflowContext`,
so it is in every checkpoint and an interrupted design resumes with the phases
already agreed.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from typing import Final

__all__ = [
    "MAX_PHASES",
    "PhasePlan",
    "PlanError",
    "PlanPhase",
    "PlanReceipt",
    "PlanTransition",
    "conformance_findings",
]

MAX_PHASES: Final[int] = 32
MAX_TRANSITIONS_PER_PHASE: Final[int] = 16
MAX_OBJECTIVE_CHARS: Final[int] = 2_000
MAX_NOTES_CHARS: Final[int] = 4_000
MAX_REASON_CHARS: Final[int] = 1_000
MAX_TURNS_CEILING: Final[int] = 200
MAX_RECEIPTS: Final[int] = 128

#: The roles a ``PhaseSpec.agent_type`` takes without a discovered agent.
_ROLES: Final[frozenset[str]] = frozenset(
    {"planner", "executor", "reviewer", "explorer", "verifier", "human", "custom", "auto"}
)
#: ``mode_override`` values; empty keeps the session's mode.
_MODES: Final[tuple[str, ...]] = ("Safe", "Plan", "Yolo")
_IDENT: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]*$")


class PlanError(ValueError):
    """A refused plan edit, with the fix the author should apply."""

    def __init__(self, error: str, fix: str) -> None:
        super().__init__(error)
        self.error = error
        self.fix = fix


@dataclasses.dataclass(frozen=True)
class PlanTransition:
    """One outcome of a phase and the phase it leads to."""

    outcome: str
    target: str


@dataclasses.dataclass(frozen=True)
class PlanPhase:
    """One designed phase."""

    name: str
    objective: str
    role: str = "auto"
    mode: str = ""
    max_turns: int = 20
    transitions: tuple[PlanTransition, ...] = ()
    gate: bool = False
    notes: str = ""


@dataclasses.dataclass(frozen=True)
class PlanReceipt:
    """Audit record of one committed plan edit."""

    revision: int
    operation: str
    phase: str
    detail: str


def _ident(value: object, label: str) -> str:
    if not isinstance(value, str) or not _IDENT.match(value.strip()):
        raise PlanError(
            f"{label} {value!r} is not a lower_snake_case identifier.",
            f"Use letters, digits and underscores, starting with a letter, for the {label}.",
        )
    return value.strip()


def _text(value: object, label: str, limit: int, *, required: bool) -> str:
    if not isinstance(value, str):
        raise PlanError(f"{label} must be a string.", f"Pass the {label} as text.")
    clean = value.strip()
    if required and not clean:
        raise PlanError(f"{label} must not be empty.", f"Say what the {label} is.")
    if len(clean) > limit:
        raise PlanError(
            f"{label} is {len(clean)} characters; the limit is {limit}.",
            f"Shorten the {label}; it is rejected, never truncated.",
        )
    return clean


def _role(value: object) -> str:
    if not isinstance(value, str) or value.strip() not in _ROLES:
        raise PlanError(f"role {value!r} is not a builtin role.", f"Use one of {sorted(_ROLES)}.")
    return value.strip()


def _mode(value: object) -> str:
    if value == "":
        return ""
    for name in _MODES:
        if isinstance(value, str) and value.strip().lower() == name.lower():
            return name
    raise PlanError(
        f"mode {value!r} is not a selectable mode.",
        f"Use one of {list(_MODES)}, or an empty string to keep the session's mode.",
    )


def _turns(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_TURNS_CEILING:
        raise PlanError(
            f"max_turns {value!r} is outside 1..{MAX_TURNS_CEILING}.",
            f"Pass an integer from 1 through {MAX_TURNS_CEILING}.",
        )
    return value


@dataclasses.dataclass
class PhasePlan:
    """The ordered phases of the workflow being designed, and their edit history."""

    phases: list[PlanPhase] = dataclasses.field(default_factory=list)
    receipts: list[PlanReceipt] = dataclasses.field(default_factory=list)
    revision: int = 0
    summary: str = ""

    # -- reading ---------------------------------------------------------

    def get(self, name: str) -> PlanPhase | None:
        """Return the phase called *name*, or ``None``."""
        return next((phase for phase in self.phases if phase.name == name), None)

    @property
    def names(self) -> tuple[str, ...]:
        """The phase names in order."""
        return tuple(phase.name for phase in self.phases)

    def defects(self) -> list[str]:
        """Every structural defect, each naming the phase it concerns."""
        found: list[str] = []
        if not self.phases:
            return ["The plan has no phases, so there is no start phase. Add the first phase."]
        names = set(self.names)
        for phase in self.phases:
            for transition in phase.transitions:
                if transition.target not in names:
                    found.append(
                        f"Phase {phase.name!r} outcome {transition.outcome!r} targets "
                        f"{transition.target!r}, which is not a phase of the plan."
                    )
        reached = {self.phases[0].name}
        frontier = [self.phases[0].name]
        while frontier:
            current = self.get(frontier.pop())
            if current is None:
                continue
            for transition in current.transitions:
                if transition.target in names and transition.target not in reached:
                    reached.add(transition.target)
                    frontier.append(transition.target)
        for phase in self.phases:
            if phase.name not in reached:
                found.append(
                    f"Phase {phase.name!r} is unreachable from the start phase "
                    f"{self.phases[0].name!r}; no transition leads to it."
                )
        if all(phase.transitions for phase in self.phases):
            found.append(
                "No phase ends the workflow: every phase has a transition. Leave the last "
                "phase without outcomes."
            )
        return found

    def render(self) -> str:
        """The plan as text for tool results and prompts."""
        lines = [f"[PHASE PLAN] revision {self.revision}"]
        if not self.phases:
            lines.append("(no phases)")
        for index, phase in enumerate(self.phases, 1):
            edges = ", ".join(f"{t.outcome} -> {t.target}" for t in phase.transitions) or "ends"
            lines.append(
                f"{index}. {phase.name} (role {phase.role}, mode {phase.mode or 'session'}, "
                f"max_turns {phase.max_turns}, gate {'yes' if phase.gate else 'no'}, "
                f"file phases/{phase.name}.py): {phase.objective}"
            )
            lines.append(f"   transitions: {edges}")
            if phase.notes:
                lines.append(f"   notes: {phase.notes}")
        return "\n".join(lines)

    def design_text(self) -> str:
        """The finalized design: the plan plus the author's prose summary."""
        return f"{self.summary}\n\n{self.render()}".strip()

    # -- edits -----------------------------------------------------------

    def add_phase(
        self,
        name: str,
        objective: str,
        *,
        role: str = "auto",
        mode: str = "",
        max_turns: int = 20,
        after: str = "",
        gate: bool = False,
        notes: str = "",
    ) -> PlanReceipt:
        """Create a phase, appended or placed after the phase *after*."""
        clean = _ident(name, "phase name")
        if self.get(clean) is not None:
            raise PlanError(f"Phase {clean!r} already exists.", "Use update_phase to change it.")
        if len(self.phases) >= MAX_PHASES:
            raise PlanError(
                f"The plan already holds {MAX_PHASES} phases, the limit.",
                "Remove a phase or merge two.",
            )
        phase = PlanPhase(
            name=clean,
            objective=_text(objective, "objective", MAX_OBJECTIVE_CHARS, required=True),
            role=_role(role),
            mode=_mode(mode),
            max_turns=_turns(max_turns),
            gate=bool(gate),
            notes=_text(notes, "notes", MAX_NOTES_CHARS, required=False),
        )
        index = len(self.phases)
        if after:
            if self.get(after) is None:
                raise PlanError(
                    f"No phase is called {after!r}.",
                    f"Use one of {list(self.names)} or leave after empty.",
                )
            index = self.names.index(after) + 1
        self.phases.insert(index, phase)
        return self._commit("add_phase", clean, f"at position {index + 1}")

    def update_phase(
        self,
        name: str,
        *,
        objective: str = "",
        role: str = "",
        mode: str | None = None,
        max_turns: int = 0,
        gate: bool | None = None,
        notes: str | None = None,
    ) -> PlanReceipt:
        """Change the given fields of a phase; an omitted field keeps its value."""
        phase = self._phase(name)
        changed: list[str] = []
        new_objective, new_role, new_mode = phase.objective, phase.role, phase.mode
        new_turns, new_gate, new_notes = phase.max_turns, phase.gate, phase.notes
        if objective:
            new_objective = _text(objective, "objective", MAX_OBJECTIVE_CHARS, required=True)
            changed.append("objective")
        if role:
            new_role = _role(role)
            changed.append("role")
        if mode is not None:
            new_mode = _mode(mode)
            changed.append("mode")
        if max_turns:
            new_turns = _turns(max_turns)
            changed.append("max_turns")
        if gate is not None:
            new_gate = bool(gate)
            changed.append("gate")
        if notes is not None:
            new_notes = _text(notes, "notes", MAX_NOTES_CHARS, required=False)
            changed.append("notes")
        if not changed:
            raise PlanError(
                "update_phase changed nothing.",
                "Pass at least one of objective, role, mode, max_turns, gate or notes.",
            )
        self.phases[self.names.index(phase.name)] = dataclasses.replace(
            phase,
            objective=new_objective,
            role=new_role,
            mode=new_mode,
            max_turns=new_turns,
            gate=new_gate,
            notes=new_notes,
        )
        return self._commit("update_phase", phase.name, ", ".join(sorted(changed)))

    def remove_phase(self, name: str, reason: str) -> PlanReceipt:
        """Delete a phase and every transition that led to it."""
        phase = self._phase(name)
        why = _text(reason, "reason", MAX_REASON_CHARS, required=True)
        dropped: list[str] = []
        rebuilt: list[PlanPhase] = []
        for other in self.phases:
            if other.name == phase.name:
                continue
            kept = tuple(t for t in other.transitions if t.target != phase.name)
            dropped.extend(
                f"{other.name}.{t.outcome}" for t in other.transitions if t.target == phase.name
            )
            rebuilt.append(dataclasses.replace(other, transitions=kept))
        self.phases[:] = rebuilt
        detail = why + (f"; dropped transitions {', '.join(dropped)}" if dropped else "")
        return self._commit("remove_phase", phase.name, detail)

    def set_transition(self, phase: str, outcome: str, target: str) -> PlanReceipt:
        """Add the transition *outcome* of *phase*, or change where it leads."""
        source = self._phase(phase)
        label = _ident(outcome, "outcome")
        if self.get(target) is None:
            raise PlanError(
                f"Target {target!r} is not a phase of the plan.",
                f"Add the phase first, or use one of {list(self.names)}.",
            )
        existing = [t for t in source.transitions if t.outcome != label]
        if len(existing) >= MAX_TRANSITIONS_PER_PHASE:
            raise PlanError(
                f"Phase {phase!r} already has {MAX_TRANSITIONS_PER_PHASE} transitions, the limit.",
                "Remove a transition first.",
            )
        replaced = len(existing) != len(source.transitions)
        updated = dataclasses.replace(
            source, transitions=(*existing, PlanTransition(label, target))
        )
        self.phases[self.names.index(source.name)] = updated
        return self._commit(
            "set_transition",
            source.name,
            f"{label} -> {target}" + (" (changed)" if replaced else ""),
        )

    def remove_transition(self, phase: str, outcome: str) -> PlanReceipt:
        """Delete one transition of a phase."""
        source = self._phase(phase)
        kept = tuple(t for t in source.transitions if t.outcome != outcome)
        if len(kept) == len(source.transitions):
            known = [t.outcome for t in source.transitions]
            raise PlanError(
                f"Phase {phase!r} has no outcome {outcome!r}.",
                f"Its outcomes are {known}.",
            )
        self.phases[self.names.index(source.name)] = dataclasses.replace(source, transitions=kept)
        return self._commit("remove_transition", source.name, outcome)

    def finalize(self, summary: str) -> str:
        """Accept the plan: refused with every defect named while it is invalid."""
        found = self.defects()
        if found:
            raise PlanError(
                "The plan cannot be finalized: " + " ".join(found),
                "Fix each defect with add_phase, set_transition, remove_transition or "
                "remove_phase, check show_phase_plan(), then call finalize_design again.",
            )
        self.summary = _text(summary, "summary", MAX_NOTES_CHARS, required=True)
        return self.design_text()

    # -- persistence -----------------------------------------------------

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe checkpoint representation."""
        return {
            "phases": [
                {
                    "name": p.name,
                    "objective": p.objective,
                    "role": p.role,
                    "mode": p.mode,
                    "max_turns": p.max_turns,
                    "gate": p.gate,
                    "notes": p.notes,
                    "transitions": [
                        {"outcome": t.outcome, "target": t.target} for t in p.transitions
                    ],
                }
                for p in self.phases
            ],
            "receipts": [dataclasses.asdict(r) for r in self.receipts],
            "revision": self.revision,
            "summary": self.summary,
        }

    @classmethod
    def from_payload(cls, payload: object) -> PhasePlan:
        """Restore a plan; a malformed payload raises :class:`PlanError`."""
        if not isinstance(payload, Mapping):
            raise PlanError("The phase plan payload is not a mapping.", "Start a new run.")
        try:
            plan = cls(
                phases=[_phase_from(raw) for raw in _mappings(payload["phases"])],
                receipts=[
                    PlanReceipt(
                        revision=int(str(raw["revision"])),
                        operation=str(raw["operation"]),
                        phase=str(raw["phase"]),
                        detail=str(raw["detail"]),
                    )
                    for raw in _mappings(payload["receipts"])
                ],
                revision=int(str(payload["revision"])),
                summary=str(payload["summary"]),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise PlanError(
                f"The phase plan payload is malformed ({type(exc).__name__}: {exc}).",
                "Start a new run.",
            ) from exc
        if len(set(plan.names)) != len(plan.names):
            raise PlanError("The phase plan payload repeats a phase name.", "Start a new run.")
        return plan

    # -- internals -------------------------------------------------------

    def _phase(self, name: str) -> PlanPhase:
        phase = self.get(name) if isinstance(name, str) else None
        if phase is None:
            raise PlanError(
                f"No phase is called {name!r}.",
                f"Use one of {list(self.names)}, or add the phase first.",
            )
        return phase

    def _commit(self, operation: str, phase: str, detail: str) -> PlanReceipt:
        self.revision += 1
        receipt = PlanReceipt(self.revision, operation, phase, detail)
        self.receipts.append(receipt)
        del self.receipts[:-MAX_RECEIPTS]
        return receipt


def _mappings(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        raise TypeError("expected a list")
    items: list[Mapping[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise TypeError("expected a mapping")
        items.append(item)
    return items


def _phase_from(raw: Mapping[str, object]) -> PlanPhase:
    return PlanPhase(
        name=_ident(raw["name"], "phase name"),
        objective=str(raw["objective"]),
        role=_role(raw["role"]),
        mode=_mode(raw["mode"]),
        max_turns=_turns(raw["max_turns"]),
        transitions=tuple(
            PlanTransition(str(t["outcome"]), str(t["target"]))
            for t in _mappings(raw["transitions"])
        ),
        gate=raw["gate"] is True,
        notes=str(raw["notes"]),
    )


def conformance_findings(
    plan: PhasePlan,
    phase_names: Sequence[str],
    phase_specs: Mapping[str, Mapping[str, str | int | None]] | None,
) -> list[str]:
    """Compare a generated plugin's phases with the plan.

    ``phase_specs`` maps a plugin phase to its declared ``next``, ``on_reject``,
    ``on_error``, ``agent_type``, ``mode_override`` and ``max_turns``; ``None``
    when the report could not read them (a static-only validation), which skips
    everything but the names and their order. A ``PhaseSpec`` edge must be an
    outcome the plan gave that phase; the plan may name more outcomes than the
    plugin declares edges, because a custom runner routes tool outcomes in code.
    A plan role of ``auto`` and an empty plan mode leave the plugin free. Every
    finding names the phase it concerns.
    """
    found: list[str] = []
    planned = list(plan.names)
    actual = list(phase_names)
    for name in planned:
        if name not in actual:
            found.append(
                f"plan: phase {name!r} is in the design but the plugin declares no PhaseSpec for it."
            )
    for name in actual:
        if name not in planned:
            found.append(
                f"plan: the plugin declares phase {name!r}, which is not in the design; "
                "add it with add_phase in a new design or remove it from the plugin."
            )
    common_plan = [n for n in planned if n in actual]
    common_actual = [n for n in actual if n in planned]
    if common_plan != common_actual:
        found.append(
            f"plan: the plugin orders its phases {common_actual}, the design orders them "
            f"{common_plan}; the first phase is the start phase."
        )
    if phase_specs is None:
        return found
    for name in common_plan:
        phase = plan.get(name)
        spec = phase_specs.get(name)
        if phase is None or spec is None:
            continue
        allowed = {t.target for t in phase.transitions}
        for field_name in ("next", "on_reject", "on_error"):
            target = spec.get(field_name)
            if isinstance(target, str) and target not in allowed:
                found.append(
                    f"plan: phase {name!r} sets {field_name}={target!r}, but the design gives "
                    f"it no transition to {target!r} (design targets: {sorted(allowed)})."
                )
        agent_type = spec.get("agent_type")
        if phase.role != "auto" and agent_type != phase.role:
            found.append(
                f"plan: phase {name!r} has agent_type={agent_type!r}, the design says "
                f"role {phase.role!r}."
            )
        mode = spec.get("mode_override")
        if phase.mode and mode != phase.mode:
            found.append(
                f"plan: phase {name!r} has mode_override={mode!r}, the design says "
                f"mode {phase.mode!r}."
            )
        turns = spec.get("max_turns")
        if turns != phase.max_turns:
            found.append(
                f"plan: phase {name!r} has max_turns={turns!r}, the design says {phase.max_turns}."
            )
    return found
