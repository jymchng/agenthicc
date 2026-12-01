"""Workflow system (PRD-87, PRD-112, PRD-116)."""

from __future__ import annotations

import importlib
from typing import Final


# Keep the historical package-level API while avoiding importing every built-in
# runner when a caller only needs ``workflows.plugin`` or the registry.  This
# is particularly important for CLI startup: workflow implementations import
# provider, browser, and filesystem integrations that are not needed to parse
# arguments or render basic metadata.
_LAZY_EXPORTS: Final[dict[str, tuple[str, str]]] = {
    "BaseWorkflowRunner": ("agenthicc.workflows.base_runner", "BaseWorkflowRunner"),
    "WorkflowConfig": ("agenthicc.workflows.config", "WorkflowConfig"),
    "load_builtin_workflows": ("agenthicc.workflows.loader", "load_builtin_workflows"),
    "builtin_workflow_descriptors": (
        "agenthicc.workflows.registry",
        "builtin_workflow_descriptors",
    ),
    "load_builtin_workflow": ("agenthicc.workflows.loader", "load_builtin_workflow"),
    "load_python_workflows": ("agenthicc.workflows.loader", "load_python_workflows"),
    "PhaseRunRecord": ("agenthicc.workflows.plugin", "PhaseRunRecord"),
    "PhaseRole": ("agenthicc.workflows.plugin", "PhaseRole"),
    "PhaseSpec": ("agenthicc.workflows.plugin", "PhaseSpec"),
    "WorkflowContext": ("agenthicc.workflows.plugin", "WorkflowContext"),
    "WorkflowEntry": ("agenthicc.workflows.plugin", "WorkflowEntry"),
    "WorkflowParams": ("agenthicc.workflows.plugin", "WorkflowParams"),
    "WorkflowPlugin": ("agenthicc.workflows.plugin", "WorkflowPlugin"),
    "WorkflowCheckpointTopology": (
        "agenthicc.workflows.checkpoint",
        "WorkflowCheckpointTopology",
    ),
    "WorkflowRun": ("agenthicc.workflows.plugin", "WorkflowRun"),
    "_parse_output_schema": ("agenthicc.workflows.plugin", "_parse_output_schema"),
    "WorkflowRegistry": ("agenthicc.workflows.registry", "WorkflowRegistry"),
    "build_workflow_registry": ("agenthicc.workflows.registry", "build_workflow_registry"),
    "WorkflowRunner": ("agenthicc.workflows.default.runner", "WorkflowRunner"),
    "PhaseAnnotation": ("agenthicc.workflows.phase_lifecycle", "PhaseAnnotation"),
    "PhaseBoundaryError": ("agenthicc.workflows.phase_lifecycle", "PhaseBoundaryError"),
    "ResumeResolution": ("agenthicc.workflows.phase_lifecycle", "ResumeResolution"),
    "checkpoint_phase_boundary": (
        "agenthicc.workflows.phase_lifecycle",
        "checkpoint_phase_boundary",
    ),
    "publish_phase_annotation": (
        "agenthicc.workflows.phase_lifecycle",
        "publish_phase_annotation",
    ),
    "reconcile_phase_cursor": (
        "agenthicc.workflows.phase_lifecycle",
        "reconcile_phase_cursor",
    ),
    "record_phase_transition": (
        "agenthicc.workflows.phase_transition",
        "record_phase_transition",
    ),
    "CodePlan": ("agenthicc.workflows.code_plan", "CodePlan"),
    "CodePlanParams": ("agenthicc.workflows.code_plan", "CodePlanParams"),
    "CodePlanRunner": ("agenthicc.workflows.code_plan", "CodePlanRunner"),
    "CodePlanState": ("agenthicc.workflows.code_plan", "CodePlanState"),
    "CodePlanContext": ("agenthicc.workflows.code_plan", "CodePlanContext"),
    "ParallelCodePlan": (
        "agenthicc.workflows.parallel_code_plan",
        "ParallelCodePlan",
    ),
    "ParallelCodePlanRunner": (
        "agenthicc.workflows.parallel_code_plan",
        "ParallelCodePlanRunner",
    ),
    "CreateWorkflow": ("agenthicc.workflows.create_workflow", "CreateWorkflow"),
    "CreateWorkflowContext": ("agenthicc.workflows.create_workflow", "CreateWorkflowContext"),
    "CreateWorkflowParams": ("agenthicc.workflows.create_workflow", "CreateWorkflowParams"),
    "CreateWorkflowRunner": ("agenthicc.workflows.create_workflow", "CreateWorkflowRunner"),
    "CreateWorkflowState": ("agenthicc.workflows.create_workflow", "CreateWorkflowState"),
    "PhaseArtifact": ("agenthicc.workflows.create_workflow", "PhaseArtifact"),
    "GoalFlowWorkflow": ("agenthicc.workflows.goal_flow", "GoalFlowWorkflow"),
    "GoalContext": ("agenthicc.workflows.goal_flow.runner", "GoalContext"),
    "GoalFlowParams": ("agenthicc.workflows.goal_flow.runner", "GoalFlowParams"),
    "GoalFlowRunner": ("agenthicc.workflows.goal_flow.runner", "GoalFlowRunner"),
    "GoalState": ("agenthicc.workflows.goal_flow.runner", "GoalState"),
    "GoalMutationReceipt": (
        "agenthicc.workflows.goal_flow.runner",
        "GoalMutationReceipt",
    ),
    "GoalRecord": ("agenthicc.workflows.goal_flow.runner", "GoalRecord"),
    "GoalStatus": ("agenthicc.workflows.goal_flow.runner", "GoalStatus"),
    "CreateSkills": ("agenthicc.workflows.create_skills", "CreateSkills"),
    "CreateSkillsContext": ("agenthicc.workflows.create_skills", "CreateSkillsContext"),
    "CreateSkillsParams": ("agenthicc.workflows.create_skills", "CreateSkillsParams"),
    "CreateSkillsRunner": ("agenthicc.workflows.create_skills", "CreateSkillsRunner"),
    "CreateSkillsState": ("agenthicc.workflows.create_skills", "CreateSkillsState"),
    "SkillPlan": ("agenthicc.workflows.create_skills", "SkillPlan"),
    "CreateTools": ("agenthicc.workflows.create_tools", "CreateTools"),
    "CreateToolsContext": ("agenthicc.workflows.create_tools", "CreateToolsContext"),
    "CreateToolsParams": ("agenthicc.workflows.create_tools", "CreateToolsParams"),
    "CreateToolsRunner": ("agenthicc.workflows.create_tools", "CreateToolsRunner"),
    "CreateToolsState": ("agenthicc.workflows.create_tools", "CreateToolsState"),
    "ToolParam": ("agenthicc.workflows.create_tools", "ToolParam"),
    "ToolPlan": ("agenthicc.workflows.create_tools", "ToolPlan"),
    "BookChapterInfo": ("agenthicc.workflows.make_book.runner", "ChapterInfo"),
    "MakeBookContext": ("agenthicc.workflows.make_book", "MakeBookContext"),
    "MakeBookParams": ("agenthicc.workflows.make_book", "MakeBookParams"),
    "MakeBookRunner": ("agenthicc.workflows.make_book", "MakeBookRunner"),
    "MakeBookState": ("agenthicc.workflows.make_book", "MakeBookState"),
    "MakeBookWorkflow": ("agenthicc.workflows.make_book", "MakeBookWorkflow"),
    "SiteImitateContext": ("agenthicc.workflows.site_imitate", "SiteImitateContext"),
    "SiteImitateParams": ("agenthicc.workflows.site_imitate", "SiteImitateParams"),
    "SiteImitateRunner": ("agenthicc.workflows.site_imitate", "SiteImitateRunner"),
    "SiteImitateState": ("agenthicc.workflows.site_imitate", "SiteImitateState"),
    "SiteImitateWorkflow": ("agenthicc.workflows.site_imitate", "SiteImitateWorkflow"),
    "ReconstructContext": (
        "agenthicc.workflows.reconstruct_site",
        "ReconstructContext",
    ),
    "ReconstructSiteParams": (
        "agenthicc.workflows.reconstruct_site",
        "ReconstructSiteParams",
    ),
    "ReconstructSiteRunner": (
        "agenthicc.workflows.reconstruct_site",
        "ReconstructSiteRunner",
    ),
    "ReconstructSiteWorkflow": (
        "agenthicc.workflows.reconstruct_site",
        "ReconstructSiteWorkflow",
    ),
    "ReconstructState": (
        "agenthicc.workflows.reconstruct_site",
        "ReconstructState",
    ),
    "MobileFriendlyParams": ("agenthicc.workflows.mobile_friendly", "MobileFriendlyParams"),
    "MobileFriendlyWorkflow": ("agenthicc.workflows.mobile_friendly", "MobileFriendlyWorkflow"),
    "UiUxProMax": ("agenthicc.workflows.ui_ux_pro_max", "UiUxProMax"),
    "UiUxProMaxContext": ("agenthicc.workflows.ui_ux_pro_max", "UiUxProMaxContext"),
    "UiUxProMaxParams": ("agenthicc.workflows.ui_ux_pro_max", "UiUxProMaxParams"),
    "UiUxProMaxRunner": ("agenthicc.workflows.ui_ux_pro_max", "UiUxProMaxRunner"),
    "UiUxProMaxState": ("agenthicc.workflows.ui_ux_pro_max", "UiUxProMaxState"),
}


def __getattr__(name: str) -> object:
    """Resolve a legacy export only when a caller actually requests it."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "BaseWorkflowRunner",
    "WorkflowConfig",
    "load_builtin_workflows",
    "load_python_workflows",
    "PhaseRole",
    "PhaseSpec",
    "WorkflowContext",
    "WorkflowEntry",
    "WorkflowParams",
    "WorkflowPlugin",
    "WorkflowCheckpointTopology",
    "WorkflowRun",
    "PhaseRunRecord",
    "_parse_output_schema",
    "WorkflowRegistry",
    "build_workflow_registry",
    "WorkflowRunner",
    "PhaseAnnotation",
    "PhaseBoundaryError",
    "ResumeResolution",
    "checkpoint_phase_boundary",
    "publish_phase_annotation",
    "reconcile_phase_cursor",
    "record_phase_transition",
    "CodePlan",
    "CodePlanParams",
    "CodePlanRunner",
    "CodePlanState",
    "CodePlanContext",
    "ParallelCodePlan",
    "ParallelCodePlanRunner",
    "CreateWorkflow",
    "CreateWorkflowContext",
    "CreateWorkflowParams",
    "CreateWorkflowRunner",
    "CreateWorkflowState",
    "PhaseArtifact",
    "GoalContext",
    "GoalFlowParams",
    "GoalFlowRunner",
    "GoalState",
    "GoalFlowWorkflow",
    "CreateSkills",
    "CreateSkillsContext",
    "CreateSkillsParams",
    "CreateSkillsRunner",
    "CreateSkillsState",
    "SkillPlan",
    "CreateTools",
    "CreateToolsContext",
    "CreateToolsParams",
    "CreateToolsRunner",
    "CreateToolsState",
    "ToolParam",
    "ToolPlan",
    "BookChapterInfo",
    "MakeBookContext",
    "MakeBookParams",
    "MakeBookRunner",
    "MakeBookState",
    "MakeBookWorkflow",
    "SiteImitateContext",
    "SiteImitateParams",
    "SiteImitateRunner",
    "SiteImitateState",
    "SiteImitateWorkflow",
    "ReconstructContext",
    "ReconstructSiteParams",
    "ReconstructSiteRunner",
    "ReconstructSiteWorkflow",
    "ReconstructState",
    "MobileFriendlyParams",
    "MobileFriendlyWorkflow",
    "UiUxProMax",
    "UiUxProMaxContext",
    "UiUxProMaxParams",
    "UiUxProMaxRunner",
    "UiUxProMaxState",
]
