"""CreateWorkflowState — explicit state machine for the create_workflow workflow.

``create_workflow`` is a *meta-workflow*: it drives a single agent through the
phases of authoring a brand-new agenthicc :class:`~agenthicc.workflows.plugin.WorkflowPlugin`
and writing it to ``.agenthicc/workflows/<name>/``.  The directory contains a
``runner.py`` entry point and may contain workflow-specific tools and helpers.
It is modelled tightly on
``code_plan``:

* an **outer loop** (:meth:`~agenthicc.workflows.create_workflow.runner.CreateWorkflowRunner.run`)
  that evolves this state;
* an **inner loop** (each phase method) that runs agent turns until the phase's
  transition tool fires;
* **phase transitions only via tool calls** — never by parsing the agent's prose;
* a **context** (:class:`CreateWorkflowContext`) that captures the artefact each
  phase produced as a :class:`PhaseArtifact`.

State graph::

    DESIGN    → GENERATE   (design approved + finalize_design)
           ↺  → DESIGN     (design not finalized — retry)
           → EXITED     (exit_create_workflow — request needs no new workflow)
    GENERATE  → VALIDATE   (mark_generation_complete + runner-verified package)
           ↺  → GENERATE   (nothing marked complete — retry)
    VALIDATE  → SUMMARIZE  (approve_workflow AND deterministic validation passed)
           → GENERATE   (reject_workflow, or the agent approved a file that
                            failed deterministic validation — fix and retry)
    SUMMARIZE → COMPLETE
    EXITED    (terminal — agent exited without authoring)
    FAILED    (runner-local unsuccessful outcome; the session owner may pause
               a valid typed context for resume)
"""

from __future__ import annotations

import dataclasses
import time
from enum import Enum, auto
from typing import TYPE_CHECKING

from agenthicc.workflows.authoring.budget import RepairBudget
from agenthicc.workflows.create_workflow.authoring import AuthoringLease, PackageManifest
from agenthicc.workflows.create_workflow.plan import PhasePlan

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

    from agenthicc.plugins.authored_types import AuthoredRun


class CreateWorkflowState(Enum):
    """Every possible state in the create_workflow workflow."""

    DESIGN = auto()
    GENERATE = auto()
    VALIDATE = auto()
    SUMMARIZE = auto()
    COMPLETE = auto()  # terminal — success
    EXITED = auto()  # terminal — agent exited without authoring
    # A phase-level failure is terminal for this state machine, but a valid
    # typed context is still resumable when the session owner finalizes it.
    FAILED = auto()

    @property
    def is_terminal(self) -> bool:
        """True when no further phase should run."""
        return self in (
            CreateWorkflowState.COMPLETE,
            CreateWorkflowState.EXITED,
            CreateWorkflowState.FAILED,
        )


@dataclasses.dataclass
class PhaseArtifact:
    """One concrete artefact produced by a phase of a create_workflow run.

    Stored in :attr:`CreateWorkflowContext.artifacts` keyed by ``phase`` so the
    outer loop and downstream phases can inspect exactly what each phase produced
    without re-deriving it from the conversation transcript.

    :param phase: The phase that produced the artefact (``"design"``, ``"generate"``, …).
    :param kind: A short machine label for the artefact (``"design"``, ``"workflow_file"``, …).
    :param content: The primary textual content of the artefact.
    :param metadata: Structured side-channel facts (paths, ok-flags, counts).
    :param created_at: Wall-clock time the artefact was recorded.
    """

    phase: str
    kind: str
    content: str
    metadata: dict[str, object] = dataclasses.field(default_factory=dict)
    created_at: float = dataclasses.field(default_factory=time.time)


@dataclasses.dataclass
class CreateWorkflowContext:
    """Data carried across every phase of one create_workflow run.

    The runner mutates a single instance in place as the outer loop advances; the
    :attr:`artifacts` map is the durable record of what each phase produced.
    """

    intent: str
    run_id: str
    design: str = (
        ""  # approved design text (the rendered phase plan plus summary), set after DESIGN
    )
    # The structured phases the design phase edits with tools; checkpointed so an
    # interrupted design resumes with the phases already agreed (PRD-272).
    phase_plan: PhasePlan = dataclasses.field(default_factory=PhasePlan)
    workflow_name: str = ""  # lower_snake_case slug of the workflow being authored
    generated_path: str = ""  # workflow package path written during GENERATE
    generation_summary: str = ""  # agent's summary of what it generated
    validation_report: str = ""  # deterministic loader/validator report
    validation_summary: str = ""  # agent's approval summary, set on VALIDATE approve
    rejection_reason: str = ""  # set when VALIDATE routes back to GENERATE
    suggestion: str = ""  # set on EXITED — what the agent suggests instead
    fail_reason: str = ""  # set on FAILED
    repair_budget: RepairBudget = dataclasses.field(default_factory=RepairBudget)
    repair_exhausted: bool = False
    artifacts: dict[str, PhaseArtifact] = dataclasses.field(default_factory=dict)
    command_outcomes: list[dict[str, object]] = dataclasses.field(default_factory=list)
    shared_memory: ShortTermMemory | None = None  # shared across all phases
    state: CreateWorkflowState = CreateWorkflowState.DESIGN
    plan_version: str = "create_workflow.v2"
    phase_iteration: int = 0
    # Durable execution journal projected into the typed context.  The
    # checkpoint codec stores these values, while the session ConversationStore
    # remains the single conversational memory source.
    phase_attempts: dict[str, int] = dataclasses.field(default_factory=dict)
    completed_phases: list[str] = dataclasses.field(default_factory=list)
    phase_history: list[dict[str, object]] = dataclasses.field(default_factory=list)
    last_boundary: dict[str, object] = dataclasses.field(default_factory=dict)
    resume_resolution_source: str = ""
    resume_resolution_reason: str = ""
    resume_reconciled: bool = False
    # Redacted prompt-cache metadata from the latest phase turn.  It is safe to
    # checkpoint because it contains fingerprints and region names only, never
    # prompt text, conversation contents, secrets, or tool arguments.
    cache_diagnostic: dict[str, object] = dataclasses.field(default_factory=dict)
    # Bounded authoring provenance.  The runtime catalog itself remains an
    # ephemeral session object; only its redacted reference is checkpointed.
    authoring_snapshot: dict[str, object] = dataclasses.field(default_factory=dict)
    selected_tools: list[str] = dataclasses.field(default_factory=list)
    dependency_summary: dict[str, object] = dataclasses.field(default_factory=dict)
    authoring_lease: AuthoringLease | None = None
    previous_authored_digest: str | None = None
    package_manifest: PackageManifest | None = None
    validation_evidence: dict[str, object] = dataclasses.field(default_factory=dict)
    publication: dict[str, object] = dataclasses.field(default_factory=dict)

    @property
    def summary(self) -> str:
        if self.state is CreateWorkflowState.COMPLETE:
            text = f"Validated workflow {self.workflow_name!r}. {self.validation_summary}".strip()
            accepted = self.publication.get("accepted_warnings")
            if isinstance(accepted, list) and accepted:
                text += f"\nAccepted warnings ({len(accepted)}):\n" + "\n".join(
                    f"- {item}" for item in accepted if isinstance(item, str)
                )
            return text
        return self.fail_reason or self.suggestion

    @property
    def return_outputs(self) -> dict[str, str]:
        validated = self.artifacts.get("validate")
        if self.state is not CreateWorkflowState.COMPLETE or validated is None:
            return {}
        phases = validated.metadata.get("phase_names")
        names = (
            ", ".join(name for name in phases if isinstance(name, str))
            if isinstance(phases, list)
            else ""
        )
        return {"workflow": self.workflow_name, "phases": names}

    @property
    def authored_run(self) -> AuthoredRun | None:
        """Expose the staged package after the runner finishes successfully."""
        if self.state is not CreateWorkflowState.COMPLETE or self.authoring_lease is None:
            return None
        from agenthicc.plugins.authored_types import AuthoredRun, PublishedArtifact, StagedWorkflow
        from agenthicc.workflows.authoring.verdict import ValidationReport

        artifact = PublishedArtifact.from_payload(self.publication.get("artifact"))
        return AuthoredRun(
            self.run_id,
            str(self.publication["session_id"]),
            str(self.publication["model"]),
            (
                StagedWorkflow(
                    artifact, ValidationReport(artifact.digest, ()), self.authoring_lease
                ),
            ),
        )

    def add_artifact(self, artifact: PhaseArtifact) -> None:
        """Record *artifact*, keyed by its phase (latest write for a phase wins)."""
        self.artifacts[artifact.phase] = artifact
