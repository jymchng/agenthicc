"""The built-in ``mobile_friendly`` workflow: registration, topology, phases and resume."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from agenthicc.tools.base import tool_name
from agenthicc.workflows.checkpoint import (
    WorkflowCheckpointTopology,
    context_from_payload,
    context_to_payload,
)
from agenthicc.workflows.mobile_friendly import (
    MobileContext,
    MobileFriendlyParams,
    MobileFriendlyWorkflow,
    MobileState,
)
from agenthicc.workflows.mobile_friendly.definition import phase_pairs
from agenthicc.workflows.mobile_friendly.prompts import PROMPTS
from agenthicc.workflows.mobile_friendly.runner import (
    MobileFriendlyRunner,
    _transition_tools,
)
from agenthicc.workflows.mobile_friendly.state import AUDIT_EXCLUDED, PHASES
from agenthicc.workflows.registry import build_workflow_registry, builtin_workflow_descriptors

pytestmark = pytest.mark.unit


def _context(**values: object) -> MobileContext:
    base: dict[str, object] = {
        "intent": "Make the dashboard usable on a phone.",
        "scope": "entire application",
        "audit_only": False,
        "run_id": "run-1",
    }
    return MobileContext(**{**base, **values})  # type: ignore[arg-type]


# ── registration ─────────────────────────────────────────────────────────────


def test_it_is_a_registered_built_in_that_loads() -> None:
    assert "mobile_friendly" in [d.name for d in builtin_workflow_descriptors()]

    plugin = build_workflow_registry(load_external=False).get("mobile_friendly")

    assert plugin is MobileFriendlyWorkflow
    assert plugin.phase_names() == list(PHASES)
    assert plugin.mode_bindings == []
    assert plugin.invocation.agent_callable is False


def test_every_phase_has_a_brief_and_at_least_one_transition_tool() -> None:
    assert set(PROMPTS) == set(PHASES)
    for phase in PHASES:
        assert phase_pairs(phase)
    spec = {p.name: p for p in MobileFriendlyWorkflow.phases}
    assert spec["scope_approval"].on_reject == "implementation_plan"
    assert spec["refinement_verification"].on_reject == "implementation"
    assert spec["final_report"].next is None


# ── parameters ───────────────────────────────────────────────────────────────


def test_parameters_are_validated() -> None:
    assert MobileFriendlyWorkflow.build_params({}) == MobileFriendlyParams()
    assert MobileFriendlyWorkflow.build_params({"scope": " /checkout ", "audit_only": True}) == (
        MobileFriendlyParams(scope="/checkout", audit_only=True)
    )
    for bad in ({"scope": ""}, {"audit_only": "yes"}, {"depth": 3}):
        with pytest.raises(ValueError):
            MobileFriendlyWorkflow.build_params(bad)


# ── topology ─────────────────────────────────────────────────────────────────


def test_the_full_topology_is_every_phase_with_its_edges() -> None:
    topology = MobileFriendlyWorkflow.resolve_checkpoint_topology({})

    assert topology.phase_names == PHASES
    assert topology.profile == "implementation"
    index = topology.index
    assert topology.next_phases[index["implementation_plan"]] == "scope_approval"
    assert topology.reject_phases[index["scope_approval"]] == "implementation_plan"
    assert topology.next_phases[index["final_report"]] is None


def test_the_audit_topology_is_valid_and_skips_what_an_audit_never_does() -> None:
    # An edge into a phase the audit omits would make the topology invalid, which
    # is what a checkpoint written at the first phase boundary would have hit.
    topology = MobileFriendlyWorkflow.resolve_checkpoint_topology({"audit_only": True})

    assert isinstance(topology, WorkflowCheckpointTopology)
    assert not set(topology.phase_names) & AUDIT_EXCLUDED
    assert topology.profile == "audit"
    assert topology.next_phases[topology.index["implementation_plan"]] == "final_report"
    assert all(edge is None for edge in topology.reject_phases)


def test_a_tampered_topology_payload_is_refused() -> None:
    with pytest.raises(ValueError):
        MobileFriendlyWorkflow.resolve_checkpoint_topology({"audit_only": "yes"})
    with pytest.raises(ValueError):
        MobileFriendlyWorkflow.resolve_checkpoint_topology({"selected_phase_names": "all"})


# ── checkpoint codec ─────────────────────────────────────────────────────────


def test_a_context_survives_the_checkpoint_codec_unchanged() -> None:
    context = _context(
        state=MobileState.GAP_ANALYSIS,
        phase_iteration=4,
        phase_attempts={"reconnaissance": 2},
        phase_outputs={"reconnaissance": "Next.js, Tailwind."},
        completed_phases=["reconnaissance", "application_interrogation"],
        phase_history=[{"phase": "reconnaissance", "outcome": "recorded", "summary": "s"}],
        selected_phase_names=list(PHASES),
        profile="implementation",
    )

    payload = context_to_payload(context, workflow=MobileFriendlyWorkflow)
    restored = context_from_payload(payload, memory=None, workflow=MobileFriendlyWorkflow)

    assert payload is not None
    assert isinstance(restored, MobileContext)
    assert context_to_payload(restored, workflow=MobileFriendlyWorkflow) == payload
    assert restored.state is MobileState.GAP_ANALYSIS
    assert restored.phase_attempts == {"reconnaissance": 2}


@pytest.mark.parametrize(
    "bad",
    [
        {"state": "NOT_A_PHASE"},
        {"audit_only": "no"},
        {"phase_history": "x"},
        {"phase_iteration": "3"},
        {"finding_ids": [1]},
    ],
)
def test_a_damaged_checkpoint_is_refused_with_a_reason(bad: dict[str, object]) -> None:
    payload = MobileFriendlyWorkflow.checkpoint_context_to_payload(_context())
    assert payload is not None

    with pytest.raises(ValueError):
        MobileFriendlyWorkflow.checkpoint_context_from_payload({**payload, **bad})


# ── transition tools ─────────────────────────────────────────────────────────


async def test_a_transition_tool_takes_only_a_summary_and_fixes_its_outcome() -> None:
    event = asyncio.Event()
    data: dict[str, object] = {}
    tools = {
        tool_name(tool): tool
        for tool in _transition_tools(event, data, phase_pairs("implementation_plan"))
    }

    assert set(tools) == {"audit_plan_ready", "plan_ready_for_approval"}
    schema = tools["plan_ready_for_approval"].__lauren_ai_tool__.parameters["input_schema"]  # type: ignore[union-attr]
    assert set(schema["properties"]) == {"summary"}

    result = await tools["plan_ready_for_approval"](summary="Plan written.")  # type: ignore[operator]

    assert result["ok"] is True
    assert event.is_set()
    assert data["outcome"] == "approval_ready"
    assert data["summary"] == "Plan written."


# ── the state machine ────────────────────────────────────────────────────────


def _runner(outcomes: dict[str, str]) -> tuple[MobileFriendlyRunner, list[tuple[str, str | None]]]:
    runner = object.__new__(MobileFriendlyRunner)
    boundaries: list[tuple[str, str | None]] = []

    async def invoke(ctx: MobileContext, name: str, memory: object) -> tuple[str, str]:
        return outcomes.get(name, "done"), f"{name} recorded"

    runner._invoke = invoke  # type: ignore[method-assign,assignment]
    runner._boundary = lambda ctx, done, nxt, outcome: boundaries.append((done, nxt))  # type: ignore[method-assign,assignment]
    return runner, boundaries


def _filled(*, audit: bool = False) -> MobileContext:
    context = _context(audit_only=audit, state=MobileState.IMPLEMENTATION_PLAN)
    context.phase_outputs = {phase: "recorded" for phase in PHASES[:7]}
    return context


@pytest.mark.parametrize(
    ("phase", "outcome", "expected"),
    [
        ("reconnaissance", "recorded", MobileState.APPLICATION_INTERROGATION),
        ("mobile_architecture", "specified", MobileState.IMPLEMENTATION_PLAN),
        ("implementation_plan", "approval_ready", MobileState.SCOPE_APPROVAL),
        ("scope_approval", "approved", MobileState.IMPLEMENTATION),
        ("scope_approval", "changes_requested", MobileState.IMPLEMENTATION_PLAN),
        ("implementation", "implemented", MobileState.RESPONSIVE_TESTING),
        ("responsive_testing", "tested", MobileState.REFINEMENT_VERIFICATION),
        ("refinement_verification", "verified", MobileState.FINAL_REPORT),
        ("refinement_verification", "refinement_requested", MobileState.IMPLEMENTATION),
        ("final_report", "reported", MobileState.COMPLETE),
    ],
)
async def test_each_phase_moves_the_cursor_by_the_outcome_the_tool_recorded(
    phase: str, outcome: str, expected: MobileState
) -> None:
    runner, boundaries = _runner({phase: outcome})
    context = _filled()

    state = await runner._phase(context, MagicMock(), phase)

    assert state is expected and context.state is expected
    assert context.completed_phases == [phase]
    assert context.phase_history[-1]["outcome"] == outcome
    assert boundaries == [(phase, None if expected.is_terminal else expected.phase_name)]


async def test_a_phase_recorded_twice_is_completed_once() -> None:
    runner, _ = _runner({"implementation": "implemented"})
    context = _filled()

    await runner._phase(context, MagicMock(), "implementation")
    await runner._phase(context, MagicMock(), "implementation")

    assert context.completed_phases == ["implementation"]
    assert len(context.phase_history) == 2


async def test_the_plan_needs_every_earlier_phase_recorded() -> None:
    runner, _ = _runner({"implementation_plan": "approval_ready"})
    context = _filled()
    del context.phase_outputs["gap_analysis"]

    with pytest.raises(ValueError, match="prerequisites missing"):
        await runner._phase(context, MagicMock(), "implementation_plan")


async def test_an_audit_ends_at_the_report_and_cannot_ask_for_approval() -> None:
    runner, _ = _runner({"implementation_plan": "audit_ready"})
    context = _filled(audit=True)
    assert (
        await runner._phase(context, MagicMock(), "implementation_plan") is MobileState.FINAL_REPORT
    )

    runner, _ = _runner({"implementation_plan": "approval_ready"})
    with pytest.raises(ValueError, match="audit_plan_ready"):
        await runner._phase(_filled(audit=True), MagicMock(), "implementation_plan")


async def test_a_plan_outcome_that_is_neither_route_is_refused() -> None:
    runner, _ = _runner({"implementation_plan": "wrong"})

    with pytest.raises(ValueError, match="plan_ready_for_approval"):
        await runner._phase(_filled(), MagicMock(), "implementation_plan")


# ── run: parameters and memory ───────────────────────────────────────────────


async def test_run_reads_the_typed_params_the_session_built() -> None:
    runner = object.__new__(MobileFriendlyRunner)
    config = MagicMock()
    config.params = MobileFriendlyParams(scope="/checkout", audit_only=True)
    config.workflow_handle = None
    config.session_memory = MagicMock()
    runner._cfg = config
    seen: list[MobileContext] = []

    async def drive(ctx: MobileContext, memory: object) -> MobileContext:
        seen.append(ctx)
        return ctx

    runner._drive = drive  # type: ignore[method-assign,assignment]
    runner._phase_executor = MagicMock()

    await runner.run("Audit the checkout.")

    (ctx,) = seen
    assert (ctx.scope, ctx.audit_only, ctx.profile) == ("/checkout", True, "audit")
    assert not set(ctx.selected_phase_names) & AUDIT_EXCLUDED
    assert ctx.shared_memory is config.session_memory


async def test_run_without_typed_params_audits_nothing_and_covers_the_whole_application() -> None:
    runner = object.__new__(MobileFriendlyRunner)
    config = MagicMock()
    config.params = None
    config.workflow_handle = None
    runner._cfg = config
    seen: list[MobileContext] = []

    async def drive(ctx: MobileContext, memory: object) -> MobileContext:
        seen.append(ctx)
        return ctx

    runner._drive = drive  # type: ignore[method-assign,assignment]
    runner._phase_executor = MagicMock()

    await runner.run("Improve mobile.")

    assert (seen[0].scope, seen[0].audit_only) == ("entire application", False)
    assert seen[0].selected_phase_names == list(PHASES)


# ── resume ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("state", sorted(AUDIT_EXCLUDED))
def test_an_audit_resume_rejects_an_excluded_cursor_before_any_dispatch(state: str) -> None:
    runner = object.__new__(MobileFriendlyRunner)
    context = _context(audit_only=True, state=MobileState[state.upper()])

    with pytest.raises(ValueError, match="excluded from the selected workflow topology"):
        asyncio.run(runner.resume(context))


def test_resume_refuses_anything_but_its_own_context() -> None:
    runner = object.__new__(MobileFriendlyRunner)

    with pytest.raises(TypeError):
        asyncio.run(runner.resume(object()))
