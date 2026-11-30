"""An editable, ordered list of work units for a workflow to iterate over (PRD-272).

A generated workflow that wants the executing agent to manage a queue of work,
as ``goal_flow`` does with its goals, opts in here instead of hand-writing the
mechanism. A :class:`WorkPlan` holds *work units*. Every unit runs the same
phase code, so the agent changes what work is queued, never what code runs: the
helper has no operation that defines a prompt, a tool or a capability.

What makes the edits safe, and what the helper's tests assert:

* units have stable ids (``u1``, ``u2``, ...), never positions;
* every mutation takes a reason (an append or insert takes the unit text) and
  commits one :class:`PlanReceipt` with a new revision;
* deletion is logical: the unit stays in the plan with status ``deleted``;
* ``skip`` never claims the unit was verified: its status is ``skipped``;
* the plan is bounded (unit count, text length, reason length, receipts);
* the whole plan round-trips through :meth:`WorkPlan.to_payload` and
  :meth:`WorkPlan.from_payload`, so it can live in a workflow checkpoint;
* :meth:`WorkPlan.render` is for the dynamic prompt region, so an edit never
  invalidates the stable prompt cache.

``goal_flow`` keeps its own implementation (the owner's decision, PRD-272
section 4.1): this module is new code that follows ``goal_flow``'s receipts and
limits, and the tests compare them.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from enum import Enum
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from agenthicc.tools.base import ToolLike

__all__ = [
    "PlanError",
    "PlanOperation",
    "PlanReceipt",
    "UnitStatus",
    "WorkPlan",
    "WorkUnit",
    "make_work_plan_tools",
]

DEFAULT_MAX_UNITS = 1_000
DEFAULT_MAX_TEXT_CHARS = 4_096
DEFAULT_MAX_REASON_CHARS = 2_048
MAX_RECEIPTS = 128

PlanOperation = Literal["append", "insert", "postpone", "skip", "bring_forward", "delete"]
_OPERATIONS: frozenset[str] = frozenset(
    {"append", "insert", "postpone", "skip", "bring_forward", "delete"}
)


class PlanError(ValueError):
    """A refused plan mutation, with the fix the agent should apply."""

    def __init__(self, error: str, fix: str) -> None:
        super().__init__(error)
        self.error = error
        self.fix = fix


class UnitStatus(str, Enum):
    """Durable lifecycle state of one work unit."""

    PENDING = "pending"
    ACTIVE = "active"
    POSTPONED = "postponed"
    DONE = "done"
    SKIPPED = "skipped"
    DELETED = "deleted"

    @property
    def is_terminal(self) -> bool:
        """Whether the unit can no longer run."""
        return self in {UnitStatus.DONE, UnitStatus.SKIPPED, UnitStatus.DELETED}


@dataclasses.dataclass
class WorkUnit:
    """One stable-identity unit of queued work."""

    unit_id: str
    text: str
    status: UnitStatus = UnitStatus.PENDING
    created_revision: int = 0
    evidence: str = ""

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe checkpoint representation."""
        return {
            "unit_id": self.unit_id,
            "text": self.text,
            "status": self.status.value,
            "created_revision": self.created_revision,
            "evidence": self.evidence,
        }


@dataclasses.dataclass(frozen=True)
class PlanReceipt:
    """Audit record of one committed mutation."""

    revision: int
    operation: PlanOperation
    unit_id: str
    index: int
    previous_status: str | None
    new_status: str
    reason: str

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe receipt."""
        return dataclasses.asdict(self)


def _bounded_text(value: object, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlanError(f"{label} must be a non-empty string.", f"Pass a non-empty {label}.")
    text = value.strip()
    if len(text) > limit:
        raise PlanError(
            f"{label} is {len(text)} characters; the limit is {limit}.",
            f"Shorten the {label}; it is rejected, never truncated.",
        )
    return text


@dataclasses.dataclass
class WorkPlan:
    """The ordered, editable list of work units and its mutation history."""

    units: list[WorkUnit] = dataclasses.field(default_factory=list)
    receipts: list[PlanReceipt] = dataclasses.field(default_factory=list)
    revision: int = 0
    next_number: int = 1
    max_units: int = DEFAULT_MAX_UNITS
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS
    max_reason_chars: int = DEFAULT_MAX_REASON_CHARS

    # -- reading ---------------------------------------------------------

    def get(self, unit_id: str) -> WorkUnit | None:
        """Return the unit with *unit_id*, or ``None``."""
        return next((unit for unit in self.units if unit.unit_id == unit_id), None)

    def live_units(self) -> list[WorkUnit]:
        """The units that have not been deleted, in order."""
        return [unit for unit in self.units if unit.status is not UnitStatus.DELETED]

    def next_unit(self) -> WorkUnit | None:
        """The unit to run next: the active one, else the first pending, else postponed."""
        for wanted in (UnitStatus.ACTIVE, UnitStatus.PENDING, UnitStatus.POSTPONED):
            for unit in self.units:
                if unit.status is wanted:
                    return unit
        return None

    def render(self) -> str:
        """The plan as a table for the dynamic prompt region."""
        lines = [f"[WORK PLAN] revision {self.revision}"]
        if not self.units:
            lines.append("(no units)")
        for unit in self.units:
            note = f" - {unit.evidence}" if unit.evidence else ""
            lines.append(f"{unit.unit_id} [{unit.status.value}] {unit.text}{note}")
        return "\n".join(lines)

    # -- runner-owned transitions (not agent tools) ----------------------

    def start(self, unit_id: str) -> None:
        """Mark a pending or postponed unit active; the runner calls this."""
        unit = self._require(unit_id)
        if unit.status not in {UnitStatus.PENDING, UnitStatus.POSTPONED}:
            raise PlanError(
                f"Unit {unit_id} is {unit.status.value}, so it cannot start.",
                "Start only a pending or postponed unit.",
            )
        unit.status = UnitStatus.ACTIVE

    def complete(self, unit_id: str, evidence: str) -> None:
        """Mark the active unit done with the evidence the runner observed."""
        unit = self._require(unit_id)
        if unit.status is not UnitStatus.ACTIVE:
            raise PlanError(
                f"Unit {unit_id} is {unit.status.value}, not active.",
                "Complete only the active unit.",
            )
        unit.status = UnitStatus.DONE
        unit.evidence = evidence.strip()[: self.max_text_chars]

    # -- agent-visible mutations ----------------------------------------

    def append(self, text: str) -> PlanReceipt:
        """Add a pending unit at the end."""
        return self.insert(len(self.units), text, operation="append")

    def insert(self, index: int, text: str, *, operation: PlanOperation = "insert") -> PlanReceipt:
        """Add a pending unit at a zero-based position from 0 through the list length."""
        clean = _bounded_text(text, "unit text", self.max_text_chars)
        if isinstance(index, bool) or not isinstance(index, int):
            raise PlanError("index must be an integer.", "Pass a zero-based integer index.")
        if not 0 <= index <= len(self.units):
            raise PlanError(
                f"index {index} is outside 0..{len(self.units)}.",
                f"Pass an index from 0 through {len(self.units)}.",
            )
        if len(self.units) >= self.max_units:
            raise PlanError(
                f"The plan already holds {self.max_units} units, the limit.",
                "Skip or delete units that are no longer needed, or finish the plan first.",
            )
        unit = WorkUnit(
            f"u{self.next_number}", clean, UnitStatus.PENDING, created_revision=self.revision + 1
        )
        self.next_number += 1
        self.units.insert(index, unit)
        return self._commit(operation, unit, index, None, clean)

    def postpone(self, unit_id: str, reason: str) -> PlanReceipt:
        """Defer a pending unit until the other eligible units have run."""
        unit, clean = self._editable(unit_id, reason, {UnitStatus.PENDING})
        previous = unit.status
        unit.status = UnitStatus.POSTPONED
        return self._commit("postpone", unit, self.units.index(unit), previous, clean)

    def bring_forward(self, unit_id: str, reason: str) -> PlanReceipt:
        """Move a pending or postponed unit to the front of the eligible work."""
        unit, clean = self._editable(unit_id, reason, {UnitStatus.PENDING, UnitStatus.POSTPONED})
        previous = unit.status
        self.units.remove(unit)
        front = next(
            (i for i, other in enumerate(self.units) if not other.status.is_terminal),
            len(self.units),
        )
        self.units.insert(front, unit)
        unit.status = UnitStatus.PENDING
        return self._commit("bring_forward", unit, front, previous, clean)

    def skip(self, unit_id: str, reason: str) -> PlanReceipt:
        """Skip a unit without claiming it was verified."""
        unit, clean = self._editable(
            unit_id, reason, {UnitStatus.PENDING, UnitStatus.POSTPONED, UnitStatus.ACTIVE}
        )
        previous = unit.status
        unit.status = UnitStatus.SKIPPED
        unit.evidence = f"skipped: {clean}"
        return self._commit("skip", unit, self.units.index(unit), previous, clean)

    def delete(self, unit_id: str, reason: str) -> PlanReceipt:
        """Logically delete a unit; its history stays in the plan."""
        unit, clean = self._editable(
            unit_id,
            reason,
            {UnitStatus.PENDING, UnitStatus.POSTPONED, UnitStatus.ACTIVE, UnitStatus.SKIPPED},
        )
        previous = unit.status
        unit.status = UnitStatus.DELETED
        unit.evidence = f"deleted: {clean}"
        return self._commit("delete", unit, self.units.index(unit), previous, clean)

    # -- persistence -----------------------------------------------------

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe checkpoint representation."""
        return {
            "units": [unit.to_payload() for unit in self.units],
            "receipts": [receipt.to_payload() for receipt in self.receipts],
            "revision": self.revision,
            "next_number": self.next_number,
            "max_units": self.max_units,
            "max_text_chars": self.max_text_chars,
            "max_reason_chars": self.max_reason_chars,
        }

    @classmethod
    def from_payload(cls, payload: object) -> WorkPlan:
        """Restore a plan; a malformed payload raises :class:`PlanError`."""
        if not isinstance(payload, Mapping):
            raise PlanError("The work plan payload is not a mapping.", "Start a new plan.")
        try:
            units = [
                WorkUnit(
                    unit_id=str(raw["unit_id"]),
                    text=str(raw["text"]),
                    status=UnitStatus(str(raw["status"])),
                    created_revision=int(str(raw["created_revision"])),
                    evidence=str(raw.get("evidence", "")),
                )
                for raw in _mappings(payload.get("units"))
            ]
            receipts: list[PlanReceipt] = []
            for raw in _mappings(payload.get("receipts")):
                operation = str(raw["operation"])
                if operation not in _OPERATIONS:
                    raise KeyError(operation)
                previous = raw.get("previous_status")
                receipts.append(
                    PlanReceipt(
                        revision=int(str(raw["revision"])),
                        operation=cast("PlanOperation", operation),
                        unit_id=str(raw["unit_id"]),
                        index=int(str(raw["index"])),
                        previous_status=str(previous) if previous is not None else None,
                        new_status=str(raw["new_status"]),
                        reason=str(raw["reason"]),
                    )
                )
            plan = cls(
                units=units,
                receipts=receipts,
                revision=int(str(payload["revision"])),
                next_number=int(str(payload["next_number"])),
                max_units=int(str(payload["max_units"])),
                max_text_chars=int(str(payload["max_text_chars"])),
                max_reason_chars=int(str(payload["max_reason_chars"])),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise PlanError(
                f"The work plan payload is malformed ({type(exc).__name__}: {exc}).",
                "Start a new plan.",
            ) from exc
        ids = [unit.unit_id for unit in plan.units]
        if len(set(ids)) != len(ids):
            raise PlanError("The work plan payload repeats a unit id.", "Start a new plan.")
        return plan

    # -- internals -------------------------------------------------------

    def _require(self, unit_id: str) -> WorkUnit:
        unit = self.get(unit_id) if isinstance(unit_id, str) else None
        if unit is None:
            known = ", ".join(u.unit_id for u in self.units) or "(none)"
            raise PlanError(
                f"No unit has the id {unit_id!r}.",
                f"Use a unit id from the current plan: {known}.",
            )
        return unit

    def _editable(
        self, unit_id: str, reason: str, allowed: set[UnitStatus]
    ) -> tuple[WorkUnit, str]:
        unit = self._require(unit_id)
        clean = _bounded_text(reason, "reason", self.max_reason_chars)
        if unit.status not in allowed:
            raise PlanError(
                f"Unit {unit_id} is {unit.status.value}, which this operation cannot change.",
                "Pick a unit in a state the operation accepts; see the current plan.",
            )
        return unit, clean

    def _commit(
        self,
        operation: PlanOperation,
        unit: WorkUnit,
        index: int,
        previous: UnitStatus | None,
        reason: str,
    ) -> PlanReceipt:
        self.revision += 1
        receipt = PlanReceipt(
            revision=self.revision,
            operation=operation,
            unit_id=unit.unit_id,
            index=index,
            previous_status=previous.value if previous is not None else None,
            new_status=unit.status.value,
            reason=reason,
        )
        self.receipts.append(receipt)
        del self.receipts[:-MAX_RECEIPTS]
        return receipt


def _mappings(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        raise TypeError("expected a list")
    result: list[Mapping[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise TypeError("expected a mapping")
        result.append(item)
    return result


def _outcome(plan: WorkPlan, action: Callable[[], PlanReceipt]) -> dict[str, object]:
    try:
        receipt = action()
    except PlanError as exc:
        return {
            "ok": False,
            "error": exc.error,
            "fix": exc.fix,
            "message": f"{exc.error} Fix: {exc.fix}",
        }
    return {"ok": True, "receipt": receipt.to_payload(), "plan": plan.render()}


def make_work_plan_tools(plan: WorkPlan) -> list[ToolLike]:
    """Return the six editing tools, bound to *plan*.

    The tools change the queue and nothing else: none accepts a prompt, a tool
    name or a capability. They do not end the current phase.
    """
    from lauren_ai._tools import tool
    from agenthicc.tools.capabilities import tool_control

    @tool_control
    @tool()
    async def append_unit(text: str) -> dict[str, object]:
        """Append one pending work unit to the end of the plan.

        Args:
            text: One concrete, checkable unit of work.
        """
        return _outcome(plan, lambda: plan.append(text))

    @tool_control
    @tool()
    async def insert_unit(index: int, text: str) -> dict[str, object]:
        """Insert one pending work unit at a zero-based position.

        Args:
            index: Zero-based position, from 0 through the plan's length.
            text: One concrete, checkable unit of work.
        """
        return _outcome(plan, lambda: plan.insert(index, text))

    @tool_control
    @tool()
    async def postpone_unit(unit_id: str, reason: str) -> dict[str, object]:
        """Defer a pending unit until the other eligible units have run.

        Args:
            unit_id: The stable unit id from the current plan.
            reason: Why this unit should wait.
        """
        return _outcome(plan, lambda: plan.postpone(unit_id, reason))

    @tool_control
    @tool()
    async def bring_forward_unit(unit_id: str, reason: str) -> dict[str, object]:
        """Move a pending or postponed unit to the front of the eligible work.

        Args:
            unit_id: The stable unit id from the current plan.
            reason: Why this unit should run earlier.
        """
        return _outcome(plan, lambda: plan.bring_forward(unit_id, reason))

    @tool_control
    @tool()
    async def skip_unit(unit_id: str, reason: str) -> dict[str, object]:
        """Skip a unit without claiming that it was verified.

        Args:
            unit_id: The stable unit id from the current plan.
            reason: Why this unit is not required or cannot be run.
        """
        return _outcome(plan, lambda: plan.skip(unit_id, reason))

    @tool_control
    @tool()
    async def delete_unit(unit_id: str, reason: str) -> dict[str, object]:
        """Logically delete a unit; its history stays in the plan.

        Args:
            unit_id: The stable unit id from the current plan.
            reason: Why this unit should leave the future work.
        """
        return _outcome(plan, lambda: plan.delete(unit_id, reason))

    return [append_unit, insert_unit, postpone_unit, bring_forward_unit, skip_unit, delete_unit]
