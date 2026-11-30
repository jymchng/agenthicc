"""Serializable workflow checkpoints and context codecs (PRD-156)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from agenthicc.workflows.payload import (
    payload_float,
    payload_int,
    payload_mapping,
    payload_mappings,
    payload_strings,
)

if TYPE_CHECKING:
    from agenthicc.runners.workflow_stack import FrameOrigin
    from lauren_ai._memory import ShortTermMemory
    from agenthicc.workflows.plugin import PhaseOutput, WorkflowPlugin

__all__ = [
    "CHECKPOINT_SCHEMA_VERSION",
    "CheckpointValidationError",
    "MAX_PHASE_COUNTERS",
    "WorkflowCheckpointTopology",
    "WorkflowCheckpoint",
    "context_from_payload",
    "context_to_payload",
    "resolve_workflow_checkpoint_topology",
    "topology_from_phase_specs",
    "validate_phase_counter",
    "workflow_fingerprint",
]

CHECKPOINT_SCHEMA_VERSION = 2
#: How many in-phase counters one checkpoint may carry (``phase_progress``).
MAX_PHASE_COUNTERS = 32
_MAX_PHASE_COUNTER_NAME = 64


class CheckpointValidationError(ValueError):
    """Raised when a checkpoint cannot be trusted or rehydrated."""


@dataclass(frozen=True, slots=True)
class WorkflowCheckpointTopology:
    """The executable phase graph used by one workflow run.

    ``WorkflowPlugin.phases`` is the complete registry topology.  A runner
    may execute a profile-filtered or otherwise dynamically selected subset of
    that graph, so a checkpoint must retain the topology that gave meaning to
    its phase index.  The graph is intentionally metadata only: it contains
    phase names and edges, never prompts, artifacts, credentials, or memory.
    """

    workflow_name: str
    topology_version: str
    profile: str
    phase_names: tuple[str, ...]
    next_phases: tuple[str | None, ...] = ()
    reject_phases: tuple[str | None, ...] = ()

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str)
            for value in (self.workflow_name, self.topology_version, self.profile)
        ):
            raise CheckpointValidationError("checkpoint topology identity fields must be strings")
        if not all(isinstance(name, str) for name in self.phase_names):
            raise CheckpointValidationError("checkpoint topology phase names must be strings")
        if len(self.phase_names) > 4096:
            raise CheckpointValidationError("checkpoint topology contains too many phases")
        if any(len(name) > 256 for name in self.phase_names):
            raise CheckpointValidationError("checkpoint topology phase name is too long")
        if not self.workflow_name.strip():
            raise CheckpointValidationError("checkpoint topology requires a workflow name")
        if not self.topology_version.strip():
            raise CheckpointValidationError("checkpoint topology requires a version")
        if len(self.workflow_name) > 256 or len(self.topology_version) > 256:
            raise CheckpointValidationError("checkpoint topology identity is too long")
        if len(self.profile) > 256:
            raise CheckpointValidationError("checkpoint topology profile is too long")
        if not self.phase_names:
            raise CheckpointValidationError("checkpoint topology must contain a phase")
        if any(not name.strip() for name in self.phase_names):
            raise CheckpointValidationError("checkpoint topology phase names must be non-empty")
        if len(set(self.phase_names)) != len(self.phase_names):
            raise CheckpointValidationError("checkpoint topology contains duplicate phases")
        if self.next_phases and len(self.next_phases) != len(self.phase_names):
            raise CheckpointValidationError("checkpoint topology next edges have the wrong length")
        if self.reject_phases and len(self.reject_phases) != len(self.phase_names):
            raise CheckpointValidationError(
                "checkpoint topology rejection edges have the wrong length"
            )
        known = set(self.phase_names)
        for edge in (*self.next_phases, *self.reject_phases):
            if edge is not None and edge not in known:
                raise CheckpointValidationError(
                    f"checkpoint topology references unknown phase {edge!r}"
                )

    @property
    def topology_fingerprint(self) -> str:
        """Return a stable fingerprint of the active graph and profile."""
        raw = json.dumps(
            {
                "workflow_name": self.workflow_name,
                "topology_version": self.topology_version,
                "profile": self.profile,
                "phases": [
                    {
                        "name": name,
                        "next": self.next_phases[index] if self.next_phases else None,
                        "reject": self.reject_phases[index] if self.reject_phases else None,
                    }
                    for index, name in enumerate(self.phase_names)
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @property
    def index(self) -> Mapping[str, int]:
        """Return the active phase-to-index mapping."""
        return {name: index for index, name in enumerate(self.phase_names)}

    def index_for(self, phase_name: str) -> int:
        """Return the index for a phase, rejecting phases outside this graph."""
        try:
            return self.index[phase_name]
        except KeyError as exc:
            raise CheckpointValidationError(
                f"phase {phase_name!r} is absent from the checkpoint topology"
            ) from exc


def topology_from_phase_specs(
    workflow_name: str,
    phases: Sequence[object],
    *,
    topology_version: str = "workflow-phases.v1",
    profile: str = "",
) -> WorkflowCheckpointTopology:
    """Build a checkpoint topology from declarative phase-like objects.

    The helper accepts both :class:`PhaseSpec` (``next``/``on_reject``) and
    specialized plan definitions (``next_phase``/``retry_phase``).  Keeping
    this adapter here gives generic and specialized runners one contract.
    """
    materialized = tuple(phases)
    names = tuple(str(getattr(phase, "name", "")) for phase in materialized)
    next_phases = tuple(
        _normalise_topology_edge(_optional_phase_attribute(phase, "next", "next_phase"), names)
        for phase in materialized
    )
    reject_phases = tuple(
        _normalise_topology_edge(
            _optional_phase_attribute(phase, "on_reject", "retry_phase"), names
        )
        for phase in materialized
    )
    return WorkflowCheckpointTopology(
        workflow_name=workflow_name,
        topology_version=topology_version,
        profile=profile,
        phase_names=names,
        next_phases=next_phases,
        reject_phases=reject_phases,
    )


def _optional_phase_attribute(phase: object, primary: str, fallback: str) -> str | None:
    value = getattr(phase, primary, None)
    if value is None:
        value = getattr(phase, fallback, None)
    return str(value) if isinstance(value, str) else None


def _normalise_topology_edge(edge: str | None, phase_names: tuple[str, ...]) -> str | None:
    """Represent a declarative terminal target as the topology's terminal edge."""
    if edge is None or edge in phase_names:
        return edge
    if edge.strip().lower() in {"complete", "completed", "done", "exited", "failed", "blocked"}:
        return None
    return edge


def resolve_workflow_checkpoint_topology(
    workflow: type[WorkflowPlugin], context_payload: Mapping[str, object]
) -> WorkflowCheckpointTopology:
    """Resolve the exact topology for a checkpoint context.

    Specialized workflows override ``resolve_checkpoint_topology`` when their
    active phase graph depends on persisted context.  Fixed declarative
    workflows use the complete ``phases`` list by default.
    """
    topology = workflow.resolve_checkpoint_topology(dict(context_payload))
    if not isinstance(topology, WorkflowCheckpointTopology):
        raise CheckpointValidationError(
            f"workflow {workflow.name!r} returned invalid checkpoint topology metadata"
        )
    if topology.workflow_name != workflow.name:
        raise CheckpointValidationError(
            "checkpoint topology workflow name does not match the loaded workflow"
        )
    return topology


def _checkpoint_timestamp(value: object, *, field_name: str, default: float) -> float:
    """Parse one finite checkpoint timestamp or fail closed."""
    candidate: str | int | float
    if value is None:
        candidate = default
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        candidate = value
    else:
        raise CheckpointValidationError(f"{field_name} must be a finite number")
    try:
        timestamp = float(candidate)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CheckpointValidationError(f"{field_name} must be a finite number") from exc
    if not math.isfinite(timestamp):
        raise CheckpointValidationError(f"{field_name} must be a finite number")
    return timestamp


def validate_phase_counter(name: object, value: object) -> None:
    """Reject a ``phase_progress`` entry that is not a short name and a count."""
    if not isinstance(name, str) or not name.strip() or len(name) > _MAX_PHASE_COUNTER_NAME:
        raise CheckpointValidationError(
            f"a phase counter name must be 1 to {_MAX_PHASE_COUNTER_NAME} characters"
        )
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise CheckpointValidationError(f"phase counter {name!r} must be a non-negative integer")


def _encode(value: object) -> object:
    """Convert supported context values into JSON-compatible data."""
    from agenthicc.workflows.create_workflow.authoring import AuthoringLease, PackageManifest

    if isinstance(value, AuthoringLease | PackageManifest):
        return value.to_dict()
    if isinstance(value, Enum):
        return {"__enum__": value.name}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _encode(getattr(value, field.name))
            for field in dataclasses.fields(value)
            if field.name not in {"shared_memory"}
        }
    if isinstance(value, dict):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_encode(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise CheckpointValidationError(
        f"unsupported checkpoint value type: {type(value).__module__}.{type(value).__qualname__}"
    )


def _decode_enum(value: object, enum_type: type[Enum]) -> Enum | object:
    if not isinstance(value, dict) or value.get("__enum__") is None:
        return value
    name = value.get("__enum__")
    if not isinstance(name, str):
        raise CheckpointValidationError("encoded enum name must be a string")
    try:
        return enum_type[name]
    except KeyError as exc:
        raise CheckpointValidationError(f"unknown enum value {name!r}") from exc


def _phase_output_from_payload(payload: object) -> "PhaseOutput":
    from agenthicc.workflows.plugin import PhaseOutput

    data = _clean_fields(payload)
    metadata = data.get("metadata")
    approved_value = data.get("approved")
    return PhaseOutput(
        phase_name=str(data.get("phase_name", "")),
        role=str(data.get("role", "")),
        full_text=str(data.get("full_text", "")),
        structured=payload_mapping(data.get("structured")),
        approved=approved_value if isinstance(approved_value, bool) else None,
        metadata=payload_mapping(metadata),
        agent_id=str(data.get("agent_id", "")),
        duration_s=payload_float(data.get("duration_s"), 0.0),
    )


def context_to_payload(
    context: object,
    *,
    workflow: type[WorkflowPlugin] | None = None,
) -> dict[str, object]:
    """Encode one supported workflow context without serializing memory."""
    from agenthicc.workflows.code_plan.state import CodePlanContext
    from agenthicc.workflows.create_workflow.state import CreateWorkflowContext, PhaseArtifact
    from agenthicc.workflows.plugin import WorkflowContext

    # The framework encodes exactly its own three context types. Any other
    # type, a subclass of one of them included, belongs to the workflow's
    # codec first: encoding a subclass as its base would restore the base and
    # drop the fields the runner resumes from (PRD-279).
    framework_encoded = type(context) in (WorkflowContext, CodePlanContext, CreateWorkflowContext)
    custom_fields = (
        workflow.checkpoint_context_to_payload(context)
        if workflow is not None and not framework_encoded
        else None
    )
    result: dict[str, object]
    if isinstance(custom_fields, dict):
        result = {"kind": "CustomContext", "fields": _encode(custom_fields)}
    elif isinstance(context, WorkflowContext):
        result = {"kind": "WorkflowContext", "fields": _encode(context)}
    elif isinstance(context, CodePlanContext):
        result = {"kind": "CodePlanContext", "fields": _encode(context)}
    elif isinstance(context, CreateWorkflowContext):
        result = {"kind": "CreateWorkflowContext", "fields": _encode(context)}
    else:
        result = {}
    if result:
        try:
            # Validate JSON shape and finite numeric values, but deliberately
            # do not impose an artificial serialized-size ceiling.  Large
            # workflow artifacts are legitimate state; the owning checkpoint
            # store and filesystem determine practical capacity.
            json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise CheckpointValidationError("workflow context is not JSON-serializable") from exc
        return result
    # Keep the explicit type check above so a dataclass from an extension cannot
    # be silently persisted without a declared codec.
    if isinstance(context, PhaseArtifact):  # pragma: no cover - defensive
        raise CheckpointValidationError("a phase artifact is not a workflow context")
    raise CheckpointValidationError(
        f"workflow context has no checkpoint codec: {type(context).__qualname__}"
    )


def _clean_fields(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise CheckpointValidationError("context fields must be an object")
    return dict(payload)


def context_from_payload(
    payload: dict[str, object],
    *,
    memory: "ShortTermMemory | None" = None,
    workflow: type[WorkflowPlugin] | None = None,
) -> object:
    """Restore one built-in workflow context and attach shared memory."""
    from agenthicc.workflows.code_plan.state import CodePlanContext, CodePlanState
    from agenthicc.workflows.create_workflow.authoring import (
        AuthoringError,
        AuthoringLease,
        PackageManifest,
    )
    from agenthicc.workflows.create_workflow.state import (
        CreateWorkflowContext,
        CreateWorkflowState,
        PhaseArtifact,
    )
    from agenthicc.workflows.plugin import WorkflowContext

    kind = payload.get("kind")
    fields = _clean_fields(payload.get("fields"))
    if kind == "WorkflowContext":
        raw_outputs = fields.get("phase_outputs", {})
        outputs: dict[str, PhaseOutput] = (
            {str(name): _phase_output_from_payload(value) for name, value in raw_outputs.items()}
            if isinstance(raw_outputs, dict)
            else {}
        )
        raw_iterations = fields.get("phase_iterations", {})
        phase_iterations: dict[str, int] = {}
        if isinstance(raw_iterations, dict):
            for name, iteration in raw_iterations.items():
                phase_iterations[str(name)] = payload_int(iteration, 0)
        return WorkflowContext(
            intent=str(fields.get("intent", "")),
            run_id=str(fields.get("run_id", "")),
            workflow_name=str(fields.get("workflow_name", "")),
            phase_outputs=outputs,
            current_phase=(
                str(fields["current_phase"]) if fields.get("current_phase") is not None else None
            ),
            phase_iteration=payload_int(fields.get("phase_iteration"), 0),
            phase_iterations=phase_iterations,
            next_phase=(
                str(fields["next_phase"]) if fields.get("next_phase") is not None else None
            ),
        )
    if kind == "CodePlanContext":
        raw_state = fields.get("state", {"__enum__": "PLAN"})
        state = _decode_enum(raw_state, CodePlanState)
        if not isinstance(state, CodePlanState):
            state = CodePlanState.PLAN
        return CodePlanContext(
            intent=str(fields.get("intent", "")),
            run_id=str(fields.get("run_id", "")),
            plan=str(fields.get("plan", "")),
            execute_mode=str(fields.get("execute_mode", "Safe")),
            execute_summary=str(fields.get("execute_summary", "")),
            review_summary=str(fields.get("review_summary", "")),
            rejection_reason=str(fields.get("rejection_reason", "")),
            fail_reason=str(fields.get("fail_reason", "")),
            command_outcomes=(payload_mappings(fields.get("command_outcomes"))),
            shared_memory=memory,
            state=state,
            phase_iteration=payload_int(fields.get("phase_iteration"), 0),
        )
    if kind == "CreateWorkflowContext":
        from agenthicc.plugins.authored_types import PublishedArtifact, _digest
        from agenthicc.workflows.authoring.budget import RepairBudget

        if (
            "state" not in fields
            or "authoring_lease" not in fields
            or "package_manifest" not in fields
        ):
            raise CheckpointValidationError(
                "create_workflow checkpoint is missing canonical authoring state; start a new run"
            )
        raw_state = fields.get("state")
        try:
            state = _decode_enum(raw_state, CreateWorkflowState)
            if not isinstance(state, CreateWorkflowState):
                raise CheckpointValidationError("create_workflow checkpoint has an invalid state")
            raw_lease = fields.get("authoring_lease")
            lease = AuthoringLease.from_payload(raw_lease) if raw_lease is not None else None
            raw_manifest = fields.get("package_manifest")
            manifest = (
                PackageManifest.from_payload(raw_manifest) if raw_manifest is not None else None
            )
        except AuthoringError as exc:
            raise CheckpointValidationError(str(exc)) from exc
        try:
            repair_budget = RepairBudget.from_payload(fields.get("repair_budget"))
        except ValueError as exc:
            raise CheckpointValidationError(f"{exc}; start a new run") from exc
        previous_digest = fields.get("previous_authored_digest")
        if previous_digest is not None:
            if not isinstance(previous_digest, str) or lease is None or not lease.replacing:
                raise CheckpointValidationError("workflow checkpoint has the wrong predecessor")
            try:
                _digest(previous_digest)
            except ValueError as exc:
                raise CheckpointValidationError(
                    "workflow checkpoint has an invalid predecessor"
                ) from exc

        intent = fields.get("intent")
        run_id = fields.get("run_id")
        workflow_name = fields.get("workflow_name")
        generated_path = fields.get("generated_path")
        if not isinstance(intent, str) or not isinstance(run_id, str):
            raise CheckpointValidationError("create_workflow checkpoint has invalid run identity")
        if not isinstance(workflow_name, str) or not isinstance(generated_path, str):
            raise CheckpointValidationError(
                "create_workflow checkpoint has invalid package identity"
            )
        if lease is not None:
            if lease.run_id != run_id or lease.workflow_name != workflow_name:
                raise CheckpointValidationError(
                    "authoring lease does not match the workflow context"
                )
            if generated_path != lease.target_path:
                raise CheckpointValidationError(
                    "generated path does not match the canonical lease target"
                )
        elif generated_path:
            raise CheckpointValidationError("generated path has no canonical authoring lease")
        if state in {
            CreateWorkflowState.VALIDATE,
            CreateWorkflowState.SUMMARIZE,
            CreateWorkflowState.COMPLETE,
        }:
            if lease is None or manifest is None:
                raise CheckpointValidationError(
                    f"{state.name} checkpoint requires a canonical authoring lease and package manifest"
                )
        if manifest is not None:
            if lease is None:
                raise CheckpointValidationError("package manifest has no canonical authoring lease")
            if (
                manifest.workflow_name != workflow_name
                or manifest.run_id != run_id
                or manifest.target_path != lease.target_path
            ):
                raise CheckpointValidationError(
                    "package manifest does not match the authoring lease"
                )
        validation_evidence = payload_mapping(fields.get("validation_evidence"))
        publication = payload_mapping(fields.get("publication"))
        if state in {CreateWorkflowState.SUMMARIZE, CreateWorkflowState.COMPLETE}:
            if manifest is None or lease is None:
                raise CheckpointValidationError(f"{state.name} checkpoint has no package manifest")
            if validation_evidence.get("package_fingerprint") != manifest.fingerprint:
                raise CheckpointValidationError(
                    "validation evidence does not match the package manifest"
                )
            evidence_id = validation_evidence.get("evidence_id")
            unsigned_evidence = {
                key: value for key, value in validation_evidence.items() if key != "evidence_id"
            }
            expected_evidence_id = hashlib.sha256(
                json.dumps(
                    unsigned_evidence,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if evidence_id != expected_evidence_id:
                raise CheckpointValidationError("validation evidence fingerprint is invalid")
            if publication.get("status") != "staged":
                raise CheckpointValidationError(f"{state.name} checkpoint has no staged package")
            if (
                publication.get("package_fingerprint") != manifest.fingerprint
                or publication.get("target_path") != lease.target_path
                or publication.get("validation_evidence_id") != evidence_id
            ):
                raise CheckpointValidationError(
                    "publication record does not match validated package evidence"
                )
            try:
                artifact = PublishedArtifact.from_payload(publication.get("artifact"))
            except ValueError as exc:
                raise CheckpointValidationError("staged package receipt is invalid") from exc
            prefix = f".agenthicc/workflows/{workflow_name}"
            if (
                artifact.kind != "workflow"
                or artifact.name != workflow_name
                or artifact.state != "staged"
                or artifact.files != tuple(f"{prefix}/{item.path}" for item in manifest.files)
                or artifact.supersedes != previous_digest
                or not isinstance(publication.get("session_id"), str)
                or not isinstance(publication.get("model"), str)
            ):
                raise CheckpointValidationError("staged package receipt has the wrong identity")
            if not isinstance(fields.get("validation_summary"), str) or not fields.get(
                "validation_summary"
            ):
                raise CheckpointValidationError(
                    f"{state.name} checkpoint has no validation approval"
                )

        from agenthicc.workflows.create_workflow.plan import PhasePlan, PlanError

        raw_plan = fields.get("phase_plan")
        if raw_plan is None and state is not CreateWorkflowState.DESIGN:
            raise CheckpointValidationError(
                f"{state.name} checkpoint has no phase plan; start a new run"
            )
        try:
            phase_plan = PhasePlan() if raw_plan is None else PhasePlan.from_payload(raw_plan)
        except PlanError as exc:
            raise CheckpointValidationError(f"phase plan is invalid: {exc.error}") from exc

        raw_artifacts = fields.get("artifacts", {})
        artifacts: dict[str, PhaseArtifact] = {}
        if isinstance(raw_artifacts, dict):
            for name, raw in raw_artifacts.items():
                if isinstance(raw, dict):
                    artifacts[str(name)] = PhaseArtifact(
                        phase=str(raw.get("phase", name)),
                        kind=str(raw.get("kind", "")),
                        content=str(raw.get("content", "")),
                        metadata=payload_mapping(raw.get("metadata")),
                        created_at=payload_float(raw.get("created_at"), time.time()),
                    )
        return CreateWorkflowContext(
            intent=intent,
            run_id=run_id,
            design=str(fields.get("design", "")),
            phase_plan=phase_plan,
            workflow_name=workflow_name,
            generated_path=generated_path,
            generation_summary=str(fields.get("generation_summary", "")),
            validation_report=str(fields.get("validation_report", "")),
            validation_summary=str(fields.get("validation_summary", "")),
            rejection_reason=str(fields.get("rejection_reason", "")),
            suggestion=str(fields.get("suggestion", "")),
            fail_reason=str(fields.get("fail_reason", "")),
            repair_budget=repair_budget,
            repair_exhausted=fields.get("repair_exhausted") is True,
            artifacts=artifacts,
            command_outcomes=(payload_mappings(fields.get("command_outcomes"))),
            shared_memory=memory,
            state=state,
            phase_iteration=payload_int(fields.get("phase_iteration"), 0),
            plan_version=str(fields.get("plan_version", "create_workflow.v2")),
            phase_attempts={
                str(key): payload_int(value, 0)
                for key, value in payload_mapping(fields.get("phase_attempts")).items()
            },
            completed_phases=payload_strings(fields.get("completed_phases")),
            phase_history=payload_mappings(fields.get("phase_history")),
            last_boundary=payload_mapping(fields.get("last_boundary")),
            resume_resolution_source=str(fields.get("resume_resolution_source", "")),
            resume_resolution_reason=str(fields.get("resume_resolution_reason", "")),
            resume_reconciled=bool(fields.get("resume_reconciled", False)),
            cache_diagnostic=payload_mapping(fields.get("cache_diagnostic")),
            authoring_snapshot=payload_mapping(fields.get("authoring_snapshot")),
            selected_tools=payload_strings(fields.get("selected_tools")),
            dependency_summary=payload_mapping(fields.get("dependency_summary")),
            authoring_lease=lease,
            previous_authored_digest=previous_digest,
            package_manifest=manifest,
            validation_evidence=validation_evidence,
            publication=publication,
        )
    if kind == "CustomContext" and workflow is not None:
        custom_context = workflow.checkpoint_context_from_payload(fields, memory)
        if custom_context is not None:
            return custom_context
        raise CheckpointValidationError(f"workflow {workflow.name} cannot restore custom context")
    raise CheckpointValidationError(f"unsupported workflow context kind: {kind!r}")


def workflow_fingerprint(plugin: type[WorkflowPlugin]) -> str:
    """Return a stable fingerprint for the workflow topology and invocation."""
    from agenthicc.workflows.plugin import WorkflowInvocation

    topology = [
        {"name": phase.name, "next": phase.next, "on_reject": phase.on_reject}
        for phase in plugin.phases
    ]
    shape: dict[str, object] = {"name": plugin.name, "phases": topology}
    if plugin.invocation != WorkflowInvocation():
        shape["invocation"] = dataclasses.asdict(plugin.invocation)
    raw = json.dumps(shape, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WorkflowCheckpoint:
    """Versioned workflow metadata pointing into session history.

    Checkpoint contexts have no framework-imposed serialized byte limit. They
    remain JSON validated and are written atomically by the checkpoint store.
    """

    run_id: str
    workflow_name: str
    conversation_id: str
    intent: str
    status: str
    current_phase: str | None
    phase_index: int
    phase_iteration: int
    conversation_cursor: int
    context: dict[str, object]
    plugin_fingerprint: str
    frame_id: str
    parent_run_id: str | None
    origin: FrameOrigin
    phase_invocation: str = ""
    revision: int = 0
    reason: str = ""
    browser: dict[str, object] = field(default_factory=dict)
    # Non-secret identity only. The named profile is resolved from the
    # current environment when the owning session is rebuilt.
    provider_profile: str = ""
    provider_profile_fingerprint: str = ""
    provider_profile_origin: str = ""
    provider_profile_history: tuple[str, ...] = ()
    # Canonical workspace root used for the run. It is an identity boundary,
    # not a list of files or a permission grant.
    workspace_root: str = ""
    # Redacted prompt-cache metadata (PRD-163). These fields never contain
    # prompt text, conversation contents, credentials, or provider cache tokens.
    cache_contract_version: str = ""
    cache_epoch: str = ""
    stable_prompt_fingerprint: str = ""
    dynamic_prompt_fingerprint: str = ""
    cache_provider_capability: str = ""
    cache_status: str = ""
    cache_invalidation_reason: str = ""
    # False is used during the short bootstrap window before a typed runner
    # context is attached. It is durable, but not safe to offer as resumable.
    context_ready: bool = True
    # Structured failure metadata. A paused checkpoint with these fields is a
    # recoverable error; terminal failed remains reserved for unsafe state.
    pause_reason: str = "none"
    failure_kind: str | None = None
    failure_message: str | None = None
    # Independent provider disposition metadata for provider-related failures.
    failure_retryable: bool | None = None
    failure_provider: str | None = None
    failure_model: str | None = None
    failure_status_code: int | None = None
    # Explicitly records the workflow-recovery axis; request retryability is
    # independent and stored in ``failure_retryable``.
    resumable: bool | None = None
    last_safe_boundary: str | None = None
    error_revision: int = 0
    # The topology actually used by the runner, including profile-specific
    # phases that need a different index from the registry's full graph.
    topology_version: str = ""
    topology_fingerprint: str = ""
    topology_profile: str = ""
    topology_phase_names: tuple[str, ...] = ()
    # Counters of the current phase that a resume must not restart (PRD-279).
    # They belong to ``current_phase`` only; entering another phase clears them.
    phase_progress: dict[str, int] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    # ``updated_at`` is the durable activity clock used when selecting the
    # latest recoverable run.
    updated_at: float = field(default_factory=time.time)
    schema_version: int = CHECKPOINT_SCHEMA_VERSION

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "frame_id": self.frame_id,
            "parent_run_id": self.parent_run_id,
            "origin": self.origin,
            "workflow_name": self.workflow_name,
            "conversation_id": self.conversation_id,
            "intent": self.intent,
            "status": self.status,
            "current_phase": self.current_phase,
            "phase_index": self.phase_index,
            "phase_iteration": self.phase_iteration,
            "conversation_cursor": self.conversation_cursor,
            "context": self.context,
            "plugin_fingerprint": self.plugin_fingerprint,
            "revision": self.revision,
            "reason": self.reason,
            "browser": self.browser,
            "provider_profile": self.provider_profile,
            "provider_profile_fingerprint": self.provider_profile_fingerprint,
            "provider_profile_origin": self.provider_profile_origin,
            "provider_profile_history": list(self.provider_profile_history),
            "workspace_root": self.workspace_root,
            "cache_contract_version": self.cache_contract_version,
            "cache_epoch": self.cache_epoch,
            "stable_prompt_fingerprint": self.stable_prompt_fingerprint,
            "dynamic_prompt_fingerprint": self.dynamic_prompt_fingerprint,
            "cache_provider_capability": self.cache_provider_capability,
            "cache_status": self.cache_status,
            "cache_invalidation_reason": self.cache_invalidation_reason,
            "context_ready": self.context_ready,
            "pause_reason": self.pause_reason,
            "failure_kind": self.failure_kind,
            "failure_message": self.failure_message,
            "failure_retryable": self.failure_retryable,
            "failure_provider": self.failure_provider,
            "failure_model": self.failure_model,
            "failure_status_code": self.failure_status_code,
            "resumable": self.resumable,
            "last_safe_boundary": self.last_safe_boundary,
            "error_revision": self.error_revision,
            "topology_version": self.topology_version,
            "topology_fingerprint": self.topology_fingerprint,
            "topology_profile": self.topology_profile,
            "topology_phase_names": list(self.topology_phase_names),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.phase_invocation:
            payload["phase_invocation"] = self.phase_invocation
        # Written only when a runner recorded a counter, so a checkpoint
        # without one keeps the bytes, and the hash, it always had.
        if self.phase_progress:
            payload["phase_progress"] = dict(self.phase_progress)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        payload["content_hash"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return payload

    @classmethod
    def from_dict(cls, raw: object) -> "WorkflowCheckpoint":
        if not isinstance(raw, dict):
            raise CheckpointValidationError("checkpoint must be a JSON object")
        schema = raw.get("schema_version")
        if type(schema) is not int or schema not in (1, CHECKPOINT_SCHEMA_VERSION):
            raise CheckpointValidationError(f"unsupported checkpoint schema: {schema!r}")
        links = {"frame_id", "parent_run_id", "origin"}
        if schema == 1 and links & raw.keys():
            raise CheckpointValidationError(
                "schema-1 checkpoint contains unexpected workflow stack fields"
            )
        if schema == CHECKPOINT_SCHEMA_VERSION and (missing_links := links - raw.keys()):
            raise CheckpointValidationError(
                f"checkpoint is missing workflow stack fields: {', '.join(sorted(missing_links))}"
            )
        required = (
            "run_id",
            "workflow_name",
            "conversation_id",
            "intent",
            "status",
            "phase_index",
            "phase_iteration",
            "conversation_cursor",
            "context",
            "plugin_fingerprint",
            "revision",
        )
        missing = [key for key in required if key not in raw]
        if missing:
            raise CheckpointValidationError(f"checkpoint is missing fields: {', '.join(missing)}")
        expected = raw.get("content_hash")
        unsigned = dict(raw)
        unsigned.pop("content_hash", None)
        canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":"))
        if expected != hashlib.sha256(canonical.encode("utf-8")).hexdigest():
            raise CheckpointValidationError("checkpoint content hash mismatch")
        if schema == 1:
            if raw["workflow_name"] == "make_agenthicc_tool":
                raise CheckpointValidationError(
                    "This workflow was renamed to create_tools. Start a new run."
                )
            # Schema 1 recorded flat workflow selections. Use the existing
            # run ID as a stable base frame and leave disk untouched until a
            # normal checkpoint save, such as the claimed resume transition.
            raw = {**raw, "frame_id": raw["run_id"], "parent_run_id": None, "origin": "selection"}
        frame_id, parent_run_id, raw_origin = raw["frame_id"], raw["parent_run_id"], raw["origin"]
        if (
            not isinstance(frame_id, str)
            or not frame_id
            or (
                parent_run_id is not None
                and (not isinstance(parent_run_id, str) or not parent_run_id)
            )
        ):
            raise CheckpointValidationError("invalid workflow checkpoint frame links")
        origin: FrameOrigin
        match raw_origin:
            case "selection":
                origin = "selection"
            case "user":
                origin = "user"
            case "agent":
                origin = "agent"
            case _:
                raise CheckpointValidationError("invalid workflow checkpoint origin")
        if not all(
            isinstance(raw[key], str)
            for key in (
                "run_id",
                "workflow_name",
                "conversation_id",
                "intent",
                "status",
                "plugin_fingerprint",
            )
        ):
            raise CheckpointValidationError("checkpoint identity fields must be strings")
        if raw["status"] not in {
            "running",
            "pausing",
            "paused",
            "resuming",
            "complete",
            "failed",
            "discarded",
        }:
            raise CheckpointValidationError(f"unsupported workflow status: {raw['status']!r}")
        if not isinstance(raw["context"], dict):
            raise CheckpointValidationError("checkpoint context must be an object")
        browser = raw.get("browser", {})
        if not isinstance(browser, dict):
            raise CheckpointValidationError("checkpoint browser metadata must be an object")
        provider_profile = raw.get("provider_profile", "")
        provider_profile_fingerprint = raw.get("provider_profile_fingerprint", "")
        provider_profile_origin = raw.get("provider_profile_origin", provider_profile)
        provider_profile_history_raw = raw.get(
            "provider_profile_history", [provider_profile] if provider_profile else []
        )
        if not isinstance(provider_profile, str):
            raise CheckpointValidationError("provider_profile must be a string")
        if (
            not isinstance(provider_profile_fingerprint, str)
            or len(provider_profile_fingerprint) > 128
        ):
            raise CheckpointValidationError("provider_profile_fingerprint must be a bounded string")
        if not isinstance(provider_profile_origin, str) or len(provider_profile_origin) > 128:
            raise CheckpointValidationError("provider_profile_origin must be a bounded string")
        if (
            not isinstance(provider_profile_history_raw, list)
            or len(provider_profile_history_raw) > 32
            or not all(
                isinstance(value, str) and len(value) <= 128
                for value in provider_profile_history_raw
            )
        ):
            raise CheckpointValidationError(
                "provider_profile_history must be a bounded string list"
            )
        workspace_root = raw.get("workspace_root", "")
        if not isinstance(workspace_root, str):
            raise CheckpointValidationError("workspace_root must be a string")
        cache_fields = (
            "cache_contract_version",
            "cache_epoch",
            "stable_prompt_fingerprint",
            "dynamic_prompt_fingerprint",
            "cache_provider_capability",
            "cache_status",
            "cache_invalidation_reason",
        )
        if not all(isinstance(raw.get(key, ""), str) for key in cache_fields):
            raise CheckpointValidationError("cache metadata fields must be strings")
        context_ready = raw.get("context_ready", True)
        if not isinstance(context_ready, bool):
            raise CheckpointValidationError("context_ready must be a boolean")
        pause_reason = raw.get("pause_reason", "none")
        if not isinstance(pause_reason, str):
            raise CheckpointValidationError("pause_reason must be a string")
        if len(pause_reason) > 64:
            raise CheckpointValidationError("pause_reason is too long")
        failure_kind = raw.get("failure_kind")
        if failure_kind is not None and not isinstance(failure_kind, str):
            raise CheckpointValidationError("failure_kind must be a string or null")
        if isinstance(failure_kind, str) and len(failure_kind) > 64:
            raise CheckpointValidationError("failure_kind is too long")
        failure_message = raw.get("failure_message")
        if failure_message is not None and not isinstance(failure_message, str):
            raise CheckpointValidationError("failure_message must be a string or null")
        if isinstance(failure_message, str) and len(failure_message) > 512:
            raise CheckpointValidationError("failure_message is too long")
        failure_retryable = raw.get("failure_retryable")
        if failure_retryable is not None and not isinstance(failure_retryable, bool):
            raise CheckpointValidationError("failure_retryable must be a boolean or null")
        failure_provider = raw.get("failure_provider")
        failure_model = raw.get("failure_model")
        for field_name, field_value in (
            ("failure_provider", failure_provider),
            ("failure_model", failure_model),
        ):
            if field_value is not None and not isinstance(field_value, str):
                raise CheckpointValidationError(f"{field_name} must be a string or null")
            if isinstance(field_value, str) and len(field_value) > 128:
                raise CheckpointValidationError(f"{field_name} is too long")
        failure_status_code = raw.get("failure_status_code")
        if failure_status_code is not None and (
            not isinstance(failure_status_code, int)
            or isinstance(failure_status_code, bool)
            or not 100 <= failure_status_code <= 599
        ):
            raise CheckpointValidationError("failure_status_code must be an HTTP status or null")
        resumable = raw.get("resumable")
        if resumable is not None and not isinstance(resumable, bool):
            raise CheckpointValidationError("resumable must be a boolean or null")
        last_safe_boundary = raw.get("last_safe_boundary")
        if last_safe_boundary is not None and not isinstance(last_safe_boundary, str):
            raise CheckpointValidationError("last_safe_boundary must be a string or null")
        if isinstance(last_safe_boundary, str) and len(last_safe_boundary) > 256:
            raise CheckpointValidationError("last_safe_boundary is too long")
        topology_version = raw.get("topology_version", "")
        topology_fingerprint = raw.get("topology_fingerprint", "")
        topology_profile = raw.get("topology_profile", "")
        topology_phase_names_raw = raw.get("topology_phase_names", [])
        if not all(
            isinstance(value, str)
            for value in (topology_version, topology_fingerprint, topology_profile)
        ):
            raise CheckpointValidationError("checkpoint topology metadata must be strings")
        if any(
            len(value) > 256 for value in (topology_version, topology_fingerprint, topology_profile)
        ):
            raise CheckpointValidationError("checkpoint topology metadata is too long")
        if not isinstance(topology_phase_names_raw, list) or not all(
            isinstance(value, str) for value in topology_phase_names_raw
        ):
            raise CheckpointValidationError("checkpoint topology phase names must be a string list")
        if len(topology_phase_names_raw) > 4096 or any(
            len(value) > 256 for value in topology_phase_names_raw
        ):
            raise CheckpointValidationError("checkpoint topology phase names are too large")
        topology_phase_names = tuple(topology_phase_names_raw)
        has_topology_metadata = bool(
            topology_version or topology_fingerprint or topology_profile or topology_phase_names
        )
        if has_topology_metadata and (
            not topology_version or not topology_fingerprint or not topology_phase_names
        ):
            raise CheckpointValidationError("checkpoint topology metadata is incomplete")
        if topology_phase_names and len(set(topology_phase_names)) != len(topology_phase_names):
            raise CheckpointValidationError("checkpoint topology contains duplicate phases")
        error_revision = raw.get("error_revision", 0)
        if (
            not isinstance(error_revision, int)
            or isinstance(error_revision, bool)
            or error_revision < 0
        ):
            raise CheckpointValidationError("error_revision must be a non-negative integer")
        numeric = ("phase_index", "phase_iteration", "conversation_cursor", "revision")
        if not all(isinstance(raw[key], int) and not isinstance(raw[key], bool) for key in numeric):
            raise CheckpointValidationError("checkpoint numeric fields must be integers")
        if any(raw[key] < 0 for key in numeric):
            raise CheckpointValidationError("checkpoint numeric fields must not be negative")
        phase = raw.get("current_phase")
        if phase is not None and not isinstance(phase, str):
            raise CheckpointValidationError("current_phase must be a string or null")
        phase_invocation = raw.get("phase_invocation", "")
        if not isinstance(phase_invocation, str):
            raise CheckpointValidationError("phase_invocation must be a string")
        phase_progress_raw = raw.get("phase_progress", {})
        if not isinstance(phase_progress_raw, dict) or len(phase_progress_raw) > MAX_PHASE_COUNTERS:
            raise CheckpointValidationError(
                f"phase_progress must be an object of at most {MAX_PHASE_COUNTERS} counters"
            )
        phase_progress: dict[str, int] = {}
        for counter_name, counter_value in phase_progress_raw.items():
            validate_phase_counter(counter_name, counter_value)
            phase_progress[counter_name] = counter_value
        created_at = _checkpoint_timestamp(
            raw.get("created_at"), field_name="created_at", default=time.time()
        )
        updated_at = _checkpoint_timestamp(
            raw.get("updated_at", created_at), field_name="updated_at", default=created_at
        )
        return cls(
            run_id=str(raw["run_id"]),
            frame_id=frame_id,
            parent_run_id=parent_run_id,
            origin=origin,
            workflow_name=str(raw["workflow_name"]),
            conversation_id=str(raw["conversation_id"]),
            intent=str(raw["intent"]),
            status=str(raw["status"]),
            current_phase=phase,
            phase_index=int(raw["phase_index"]),
            phase_iteration=int(raw["phase_iteration"]),
            phase_invocation=phase_invocation,
            conversation_cursor=int(raw["conversation_cursor"]),
            context=dict(raw["context"]),
            plugin_fingerprint=str(raw["plugin_fingerprint"]),
            revision=int(raw["revision"]),
            reason=str(raw.get("reason", "")),
            browser=dict(raw.get("browser", {}))
            if isinstance(raw.get("browser", {}), dict)
            else {},
            provider_profile=provider_profile,
            provider_profile_fingerprint=provider_profile_fingerprint,
            provider_profile_origin=provider_profile_origin,
            provider_profile_history=tuple(provider_profile_history_raw),
            workspace_root=workspace_root,
            cache_contract_version=str(raw.get("cache_contract_version", "")),
            cache_epoch=str(raw.get("cache_epoch", "")),
            stable_prompt_fingerprint=str(raw.get("stable_prompt_fingerprint", "")),
            dynamic_prompt_fingerprint=str(raw.get("dynamic_prompt_fingerprint", "")),
            cache_provider_capability=str(raw.get("cache_provider_capability", "")),
            cache_status=str(raw.get("cache_status", "")),
            cache_invalidation_reason=str(raw.get("cache_invalidation_reason", "")),
            context_ready=context_ready,
            pause_reason=pause_reason,
            failure_kind=failure_kind,
            failure_message=failure_message,
            failure_retryable=failure_retryable,
            failure_provider=failure_provider,
            failure_model=failure_model,
            failure_status_code=failure_status_code,
            resumable=resumable,
            last_safe_boundary=last_safe_boundary,
            error_revision=error_revision,
            topology_version=topology_version,
            topology_fingerprint=topology_fingerprint,
            topology_profile=topology_profile,
            topology_phase_names=topology_phase_names,
            phase_progress=phase_progress,
            created_at=created_at,
            updated_at=updated_at,
        )
