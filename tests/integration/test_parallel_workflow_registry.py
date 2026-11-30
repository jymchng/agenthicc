"""Integration coverage for discovery and checkpoint-safe workflow metadata."""

from __future__ import annotations

from agenthicc.workflows.loader import builtin_workflow_descriptors
from agenthicc.workflows.registry import build_workflow_registry


def test_parallel_code_plan_is_discoverable_without_eager_import() -> None:
    descriptor = next(
        item for item in builtin_workflow_descriptors() if item.name == "parallel_code_plan"
    )
    assert descriptor.module.endswith("parallel_code_plan.definition")
    registry = build_workflow_registry()
    plugin = registry.get("parallel_code_plan")
    assert plugin is not None
    assert plugin.phase_names() == [
        "plan",
        "decompose",
        "dispatch",
        "collect",
        "integrate",
        "verify",
        "summarize",
    ]


def test_parallel_context_checkpoint_contains_identity_not_live_resources() -> None:
    from agenthicc.workflows.parallel_code_plan import ParallelCodePlan, ParallelCodePlanContext

    context = ParallelCodePlanContext(
        intent="Implement a feature",
        run_id="run-1",
        plan="split it",
        orchestration_id="orchestration-1",
        phase="integrate",
        shared_memory=object(),
    )
    payload = ParallelCodePlan.checkpoint_context_to_payload(context)
    assert payload is not None
    assert payload["orchestration_id"] == "orchestration-1"
    assert "shared_memory" not in payload
    restored = ParallelCodePlan.checkpoint_context_from_payload(payload, memory="session-memory")
    assert isinstance(restored, ParallelCodePlanContext)
    assert restored.phase == "integrate"
    assert restored.shared_memory == "session-memory"


def test_parallel_context_is_saved_by_its_own_codec_not_as_its_base_class() -> None:
    """A subclass of a framework context keeps the fields its runner resumes from (PRD-279)."""
    from agenthicc.workflows.checkpoint import context_from_payload, context_to_payload
    from agenthicc.workflows.code_plan.definition import CodePlan
    from agenthicc.workflows.code_plan.state import CodePlanContext, CodePlanState
    from agenthicc.workflows.parallel_code_plan import ParallelCodePlan, ParallelCodePlanContext

    context = ParallelCodePlanContext(
        intent="Implement a feature",
        run_id="run-1",
        plan="split it",
        orchestration_id="orchestration-1",
        phase="integrate",
        phase_iteration=4,
    )
    assert context.current_phase == "integrate"

    payload = context_to_payload(context, workflow=ParallelCodePlan)

    assert payload["kind"] == "CustomContext"
    restored = context_from_payload(payload, memory=None, workflow=ParallelCodePlan)
    assert isinstance(restored, ParallelCodePlanContext)
    assert (restored.phase, restored.orchestration_id, restored.phase_iteration) == (
        "integrate",
        "orchestration-1",
        4,
    )
    assert context_to_payload(restored, workflow=ParallelCodePlan) == payload

    finished = ParallelCodePlanContext(intent="x", run_id="run-1", phase="complete")
    done = context_from_payload(
        context_to_payload(finished, workflow=ParallelCodePlan),
        memory=None,
        workflow=ParallelCodePlan,
    )
    assert isinstance(done, ParallelCodePlanContext)
    assert done.state is CodePlanState.COMPLETE and done.current_phase is None

    # The framework's own type is still encoded by the framework.
    plain = CodePlanContext(intent="x", run_id="run-2")
    assert context_to_payload(plain, workflow=CodePlan)["kind"] == "CodePlanContext"
