"""PRD-272 Part A: the structured phase plan the design phase builds."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from agenthicc.workflows.checkpoint import (
    CheckpointValidationError,
    context_from_payload,
    context_to_payload,
)
from agenthicc.workflows.create_workflow.phase_tools import make_design_tools
from agenthicc.workflows.create_workflow.plan import (
    MAX_PHASES,
    MAX_RECEIPTS,
    PhasePlan,
    PlanError,
    conformance_findings,
)
from agenthicc.workflows.create_workflow.state import CreateWorkflowContext
from agenthicc.workflows.create_workflow.validation import validate_workflow_file
from tests.unit.test_create_workflow import _by_name, _call
from tests.workflow_templates import write_template_package

pytestmark = pytest.mark.unit


def _plan() -> PhasePlan:
    plan = PhasePlan()
    plan.add_phase("plan", "Plan the release.", role="planner")
    plan.add_phase("verify", "Verify it.", role="verifier", gate=True)
    plan.add_phase("report", "Report.")
    plan.set_transition("plan", "planned", "verify")
    plan.set_transition("verify", "passed", "report")
    plan.set_transition("verify", "failed", "plan")
    return plan


def test_a_valid_plan_has_no_defects_and_names_each_file() -> None:
    plan = _plan()
    assert plan.defects() == []
    text = plan.finalize("A release check.")
    assert text.startswith("A release check.")
    for name in ("plan", "verify", "report"):
        assert f"phases/{name}.py" in text


def test_add_after_places_a_phase_and_edits_commit_receipts() -> None:
    plan = _plan()
    receipt = plan.add_phase("review", "Review.", after="plan")
    assert plan.names == ("plan", "review", "verify", "report")
    assert receipt.revision == plan.revision == 7
    assert [r.revision for r in plan.receipts] == list(range(1, 8))


def test_update_changes_only_the_given_fields() -> None:
    plan = _plan()
    plan.update_phase("verify", max_turns=5, notes="strict")
    phase = plan.get("verify")
    assert phase is not None
    assert (phase.max_turns, phase.notes, phase.role, phase.gate) == (5, "strict", "verifier", True)
    assert phase.objective == "Verify it."
    plan.update_phase("verify", gate=False, mode="yolo")
    phase = plan.get("verify")
    assert phase is not None and phase.gate is False and phase.mode == "Yolo"


def test_removing_a_phase_drops_the_edges_that_led_to_it_and_says_so() -> None:
    plan = _plan()
    receipt = plan.remove_phase("report", "not needed")
    assert plan.names == ("plan", "verify")
    assert "verify.passed" in receipt.detail
    verify = plan.get("verify")
    assert verify is not None and [t.outcome for t in verify.transitions] == ["failed"]


def test_set_transition_changes_an_existing_outcome_and_remove_deletes_it() -> None:
    plan = _plan()
    plan.set_transition("verify", "failed", "report")
    verify = plan.get("verify")
    assert verify is not None
    assert {t.outcome: t.target for t in verify.transitions}["failed"] == "report"
    assert len(verify.transitions) == 2
    plan.remove_transition("verify", "failed")
    verify = plan.get("verify")
    assert verify is not None and [t.outcome for t in verify.transitions] == ["passed"]


@pytest.mark.parametrize(
    ("call", "fragment"),
    [
        (lambda p: p.add_phase("Bad-Name", "x"), "lower_snake_case"),
        (lambda p: p.add_phase("plan", "x"), "already exists"),
        (lambda p: p.add_phase("new", ""), "objective"),
        (lambda p: p.add_phase("new", "x", role="wizard"), "builtin role"),
        (lambda p: p.add_phase("new", "x", mode="God"), "selectable mode"),
        (lambda p: p.add_phase("new", "x", max_turns=0), "max_turns"),
        (lambda p: p.add_phase("new", "x", after="ghost"), "ghost"),
        (lambda p: p.update_phase("ghost", objective="x"), "ghost"),
        (lambda p: p.update_phase("plan"), "changed nothing"),
        (lambda p: p.remove_phase("plan", ""), "reason"),
        (lambda p: p.set_transition("plan", "ok", "ghost"), "not a phase"),
        (lambda p: p.set_transition("plan", "Bad", "verify"), "outcome"),
        (lambda p: p.remove_transition("plan", "ghost"), "no outcome"),
    ],
)
def test_refused_edits_name_the_problem_and_change_nothing(call: object, fragment: str) -> None:
    plan = _plan()
    before = json.dumps(plan.to_payload(), sort_keys=True)
    with pytest.raises(PlanError) as caught:
        call(plan)  # type: ignore[operator]
    assert fragment in caught.value.error
    assert caught.value.fix
    assert json.dumps(plan.to_payload(), sort_keys=True) == before


def test_phase_and_receipt_limits() -> None:
    plan = PhasePlan()
    for index in range(MAX_PHASES):
        plan.add_phase(f"p{index}", "x")
    with pytest.raises(PlanError, match="limit"):
        plan.add_phase("overflow", "x")
    for index in range(MAX_RECEIPTS):
        plan.update_phase("p0", notes=f"n{index}")
    assert len(plan.receipts) == MAX_RECEIPTS


@pytest.mark.parametrize(
    ("build", "fragment"),
    [
        (lambda p: None, "no start phase"),
        (
            lambda p: (p.add_phase("a", "x"), p.add_phase("b", "x")),
            "'b' is unreachable",
        ),
        (
            lambda p: (
                p.add_phase("a", "x"),
                p.add_phase("b", "x"),
                p.set_transition("a", "go", "b"),
                p.set_transition("b", "back", "a"),
            ),
            "No phase ends the workflow",
        ),
    ],
)
def test_finalize_names_each_defect(build: object, fragment: str) -> None:
    plan = PhasePlan()
    build(plan)  # type: ignore[operator]
    with pytest.raises(PlanError) as caught:
        plan.finalize("summary")
    assert fragment in caught.value.error
    assert plan.summary == ""


def test_the_plan_round_trips_and_a_malformed_payload_is_refused() -> None:
    plan = _plan()
    plan.finalize("summary")
    restored = PhasePlan.from_payload(json.loads(json.dumps(plan.to_payload())))
    assert restored.to_payload() == plan.to_payload()
    for payload in ("x", {}, {**plan.to_payload(), "phases": "x"}):
        with pytest.raises(PlanError):
            PhasePlan.from_payload(payload)
    duplicated = plan.to_payload()
    phases = duplicated["phases"]
    assert isinstance(phases, list)
    duplicated["phases"] = [*phases, phases[0]]
    with pytest.raises(PlanError, match="repeats"):
        PhasePlan.from_payload(duplicated)


def test_an_interrupted_design_resumes_with_the_agreed_phases() -> None:
    ctx = CreateWorkflowContext(intent="build it", run_id="r")
    ctx.phase_plan.add_phase("plan", "Plan it.")
    payload = json.loads(json.dumps(context_to_payload(ctx)))
    restored = context_from_payload(payload)
    assert isinstance(restored, CreateWorkflowContext)
    assert restored.phase_plan.names == ("plan",)
    assert restored.phase_plan.revision == 1


def test_a_checkpoint_after_design_without_a_plan_is_refused() -> None:
    from agenthicc.workflows.create_workflow.state import CreateWorkflowState

    ctx = CreateWorkflowContext(intent="build it", run_id="r")
    ctx.state = CreateWorkflowState.GENERATE
    payload = json.loads(json.dumps(context_to_payload(ctx)))
    payload["fields"].pop("phase_plan")
    with pytest.raises(CheckpointValidationError):
        context_from_payload(payload)


async def test_design_tools_edit_the_context_plan_in_place_and_report_open_defects() -> None:
    plan = PhasePlan()
    tools = make_design_tools(asyncio.Event(), {}, plan)
    added = await _call(tools, "add_phase", "one", "Do it.")
    assert isinstance(added, dict) and added["ok"] is True
    assert plan.names == ("one",)
    assert (
        added["open_defects"]
        == [
            "No phase ends the workflow: every phase has a transition. Leave the last phase "
            "without outcomes."
        ]
        or added["open_defects"] == []
    )
    refused = await _call(tools, "set_transition", "one", "done", "ghost")
    assert isinstance(refused, dict) and refused["ok"] is False and "ghost" in refused["error"]
    shown = await _call(tools, "show_phase_plan")
    assert isinstance(shown, dict) and "phases/one.py" in str(shown["plan"])
    # Only the phase-plan editors and the handoffs are offered: nothing writes files.
    assert set(_by_name(tools)) == {
        "add_phase",
        "update_phase",
        "remove_phase",
        "set_transition",
        "remove_transition",
        "show_phase_plan",
        "finalize_design",
    }


# ── conformance ───────────────────────────────────────────────────────────────


def test_a_matching_plugin_has_no_conformance_findings() -> None:
    plan = _plan()
    specs = {
        "plan": {"next": "verify", "agent_type": "planner", "max_turns": 20},
        "verify": {
            "next": "report",
            "on_reject": "plan",
            "agent_type": "verifier",
            "max_turns": 20,
        },
        "report": {"agent_type": "auto", "max_turns": 20},
    }
    assert conformance_findings(plan, ["plan", "verify", "report"], specs) == []


def test_conformance_names_the_phase_that_differs() -> None:
    plan = _plan()
    findings = conformance_findings(
        plan,
        ["plan", "check", "report"],
        {"plan": {"next": "report", "agent_type": "planner", "max_turns": 20}},
    )
    text = "\n".join(findings)
    assert "phase 'verify' is in the design but the plugin declares no PhaseSpec" in text
    assert "declares phase 'check', which is not in the design" in text
    assert "phase 'plan' sets next='report'" in text


def test_conformance_reports_a_different_order_and_skips_edges_when_unreadable() -> None:
    plan = _plan()
    findings = conformance_findings(plan, ["verify", "plan", "report"], None)
    assert len(findings) == 1 and "orders its phases" in findings[0]


def test_validation_compares_a_real_package_with_the_plan(tmp_path: Path) -> None:
    package = write_template_package(tmp_path / "workflows" / "release_check")
    plain = validate_workflow_file(str(package), expected_name="release_check", root=tmp_path)
    assert plain.ok and "plan" not in plain.categories
    names = plain.phase_names
    assert names, plain.render()

    specs = plain.evidence["phase_specs"]
    assert isinstance(specs, dict)
    matching = PhasePlan()
    for name in names:
        spec = specs[name]
        matching.add_phase(
            name,
            "x",
            role=str(spec["agent_type"]),
            mode=str(spec["mode_override"] or ""),
            max_turns=int(spec["max_turns"]),
        )
    for source, target in zip(names, names[1:], strict=False):
        matching.set_transition(source, "done", target)
        matching.set_transition(source, "rejected", names[0])
    report = validate_workflow_file(
        str(package), expected_name="release_check", root=tmp_path, phase_plan=matching
    )
    assert report.ok
    assert report.categories["plan"] == "pass", report.render()
    assert not [w for w in report.warnings if w.startswith("plan:")], report.render()

    different = PhasePlan()
    different.add_phase("invented", "x")
    report = validate_workflow_file(
        str(package), expected_name="release_check", root=tmp_path, phase_plan=different
    )
    assert report.ok and report.categories["plan"] == "warning"
    assert report.categories["result"] == "warning"
    assert any("phase 'invented' is in the design" in w for w in report.warnings)
    assert any(f"declares phase {names[0]!r}" in w for w in report.warnings)


def test_conformance_compares_role_mode_and_turn_limit() -> None:
    plan = PhasePlan()
    plan.add_phase("a", "x", role="reviewer", mode="Plan", max_turns=7)
    spec = {"a": {"agent_type": "executor", "mode_override": None, "max_turns": 20}}
    text = "\n".join(conformance_findings(plan, ["a"], spec))
    assert "agent_type='executor', the design says role 'reviewer'" in text
    assert "mode_override=None, the design says mode 'Plan'" in text
    assert "max_turns=20, the design says 7" in text


def test_auto_role_and_empty_mode_leave_the_plugin_free() -> None:
    plan = PhasePlan()
    plan.add_phase("a", "x")
    spec = {"a": {"agent_type": "executor", "mode_override": "Yolo", "max_turns": 20}}
    assert conformance_findings(plan, ["a"], spec) == []


def test_a_designed_gate_must_exist_in_the_phase_module(tmp_path: Path) -> None:
    package = write_template_package(tmp_path / "workflows" / "release_check")
    report = validate_workflow_file(str(package), expected_name="release_check", root=tmp_path)
    names = report.phase_names
    assert names
    plan = PhasePlan()
    for name in names:
        plan.add_phase(name, "x", gate=True)
    module = package / "phases" / f"{names[0]}.py"
    assert module.is_file()
    module.write_text(
        module.read_text(encoding="utf-8") + "\n\ndef gate(runner, ctx):\n    return True\n"
    )
    gated = validate_workflow_file(
        str(package), expected_name="release_check", root=tmp_path, phase_plan=plan
    )
    gate_warnings = [w for w in gated.warnings if "runner-owned gate" in w]
    assert not any(f"phase {names[0]!r}" in w for w in gate_warnings)
    for name in names[1:]:
        text = (package / "phases" / f"{name}.py").read_text(encoding="utf-8")
        if "def gate(" not in text:
            assert any(f"phase {name!r}" in w for w in gate_warnings), gated.render()


def test_an_unloadable_package_is_not_compared_with_the_plan(tmp_path: Path) -> None:
    path = tmp_path / "broken.py"
    path.write_text("def broken(:\n", encoding="utf-8")
    plan = PhasePlan()
    plan.add_phase("a", "x")
    report = validate_workflow_file(
        str(path), expected_name="broken", root=tmp_path, phase_plan=plan
    )
    assert not report.ok
    assert "plan" not in report.categories
    assert not [w for w in report.warnings if w.startswith("plan:")]


def test_a_malformed_plan_in_a_checkpoint_is_refused() -> None:
    from agenthicc.workflows.create_workflow.state import CreateWorkflowState

    ctx = CreateWorkflowContext(intent="build it", run_id="r")
    ctx.state = CreateWorkflowState.GENERATE
    payload = json.loads(json.dumps(context_to_payload(ctx)))
    payload["fields"]["phase_plan"] = {"phases": "not a list"}
    with pytest.raises(CheckpointValidationError, match="phase plan is invalid"):
        context_from_payload(payload)
