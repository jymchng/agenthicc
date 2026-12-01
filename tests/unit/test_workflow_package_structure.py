"""Tests for workflow package structure reorganisation (PRD-112)."""

from __future__ import annotations

import pytest


# ── Canonical import paths ────────────────────────────────────────────────────


@pytest.mark.unit
def test_code_plan_importable_from_code_plan_package() -> None:
    from agenthicc.workflows.code_plan import CodePlan

    assert CodePlan.name == "code_plan"


@pytest.mark.unit
def test_code_plan_params_importable_from_code_plan_package() -> None:
    from agenthicc.workflows.code_plan import CodePlanParams

    p = CodePlanParams(execute_model="claude-haiku-4-5")
    assert p.execute_model == "claude-haiku-4-5"


@pytest.mark.unit
def test_code_plan_defined_in_definition_module() -> None:
    from agenthicc.workflows.code_plan.definition import CodePlan

    assert CodePlan.__module__ == "agenthicc.workflows.code_plan.definition"


@pytest.mark.unit
def test_code_plan_params_defined_in_definition_module() -> None:
    from agenthicc.workflows.code_plan.definition import CodePlanParams

    assert CodePlanParams.__module__ == "agenthicc.workflows.code_plan.definition"


@pytest.mark.unit
def test_workflow_runner_importable_from_default_package() -> None:
    from agenthicc.workflows.default import WorkflowRunner

    assert WorkflowRunner is not None


@pytest.mark.unit
def test_workflow_runner_defined_in_default_runner() -> None:
    from agenthicc.workflows.default.runner import WorkflowRunner

    assert WorkflowRunner.__module__ == "agenthicc.workflows.default.runner"


# ── Backward-compat shims still work ─────────────────────────────────────────


@pytest.mark.unit
def test_old_runner_path_still_works() -> None:
    from agenthicc.workflows import WorkflowRunner
    from agenthicc.workflows.default.runner import WorkflowRunner as WR2

    assert WorkflowRunner is WR2


@pytest.mark.unit
def test_old_builtins_code_plan_still_works() -> None:
    from agenthicc.workflows import CodePlan
    from agenthicc.workflows.code_plan.definition import CodePlan as CP2

    assert CodePlan is CP2


# ── Top-level __init__ exports all symbols ────────────────────────────────────


@pytest.mark.unit
def test_workflows_init_exports_workflow_runner() -> None:
    from agenthicc.workflows import WorkflowRunner

    assert WorkflowRunner is not None


@pytest.mark.unit
def test_workflows_init_exports_code_plan() -> None:
    from agenthicc.workflows import CodePlan, CodePlanParams

    assert CodePlan.name == "code_plan"
    assert issubclass(
        CodePlanParams,
        __import__("agenthicc.workflows.plugin", fromlist=["WorkflowParams"]).WorkflowParams,
    )


# ── loader uses canonical paths ───────────────────────────────────────────────


@pytest.mark.unit
def test_load_builtin_workflows_returns_current_builtins() -> None:
    from agenthicc.workflows.loader import load_builtin_workflows

    defs = load_builtin_workflows()
    names = {d.name for d in defs}
    assert names == {
        "code_plan",
        "parallel_code_plan",
        "copy_website",
        "create_workflow",
        "create_skills",
        "goal_flow",
        "create_tools",
        "make_book",
        "mobile_friendly",
        "reconstruct_site",
        "site_imitate",
        "ui_ux_pro_max",
    }


@pytest.mark.unit
def test_code_plan_definition_has_runner_factory() -> None:
    from agenthicc.workflows.loader import load_builtin_workflows
    from agenthicc.workflows.code_plan import CodePlanRunner
    from unittest.mock import MagicMock

    defs = {d.name: d for d in load_builtin_workflows()}
    runner = defs["code_plan"].build_runner(MagicMock(), None)
    assert isinstance(runner, CodePlanRunner)


@pytest.mark.unit
def test_specialized_workflows_are_package_imports_with_runner_modules() -> None:
    from agenthicc.workflows.copy_website import CopyWebsiteWorkflow
    from agenthicc.workflows.create_tools import CreateTools
    from agenthicc.workflows.make_book import MakeBookWorkflow
    from agenthicc.workflows.reconstruct_site import ReconstructSiteWorkflow
    from agenthicc.workflows.site_imitate import SiteImitateWorkflow

    workflows = (
        CopyWebsiteWorkflow,
        CreateTools,
        MakeBookWorkflow,
        ReconstructSiteWorkflow,
        SiteImitateWorkflow,
    )
    assert [workflow.name for workflow in workflows] == [
        "copy_website",
        "create_tools",
        "make_book",
        "reconstruct_site",
        "site_imitate",
    ]
    assert CreateTools.__module__ == "agenthicc.workflows.create_tools.definition"
    assert all(
        workflow.__module__.endswith(".runner")
        for workflow in workflows
        if workflow is not CreateTools
    )
