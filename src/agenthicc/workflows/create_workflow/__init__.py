"""create_workflow — the meta-workflow that authors new custom workflows.

Structure mirrors ``agenthicc.workflows.code_plan``:

* :mod:`.state` — typed :class:`CreateWorkflowState` enum, :class:`PhaseArtifact`,
  and the :class:`CreateWorkflowContext` carried across phases.
* :mod:`.phase_tools` — the ``@tool()`` closures that are the *only* way a phase
  can transition.
* :mod:`.inspection_tools` — read-only tools exposing the real authoring API.
* :mod:`.prompts` — the one definition of every phase prompt.
* :mod:`.toolsets` — the one definition of every phase's tool list.
* :mod:`.template` — the multi-file workflow package the author is shown to
  copy, one module per phase.
* :mod:`.validation` — deterministic import-and-check of the generated package.
* :mod:`.layout` — the always-on, warnings-only check of a generated package's
  layout. ``.template`` and ``.layout`` are imported where they are used, not
  here, so they load only when a template is shown or a package is validated.
* :mod:`.runner` — the outer state machine and its per-phase inner loops.
* :mod:`.definition` — the :class:`CreateWorkflow` plugin and its params.
"""

from __future__ import annotations

from agenthicc.workflows.create_workflow.definition import CreateWorkflow, CreateWorkflowParams
from agenthicc.workflows.create_workflow.inspection_tools import (
    make_inspection_tools,
    make_package_check_tools,
    make_session_tools,
)
from agenthicc.workflows.create_workflow.phase_tools import (
    make_design_tools,
    make_generation_tools,
    make_validation_tools,
    validate_workflow_name,
)
from agenthicc.workflows.create_workflow.runner import CreateWorkflowRunner
from agenthicc.workflows.create_workflow.catalog import (
    AUTHORING_CATALOG_VERSION,
    AuthoringSnapshotCache,
    AuthoringSnapshot,
    ToolAccessDecision,
    ToolCatalogEntry,
    build_authoring_snapshot,
    build_tool_catalog,
    explain_tool_access,
)
from agenthicc.workflows.create_workflow.authoring import (
    PENDING_MARKER_NAME,
    AuthoringError,
    AuthoringLease,
    ExistingWorkflowTarget,
    PackageFile,
    PackageManifest,
    begin_authoring,
    canonical_workflow_path,
    finalize_authoring,
    inspect_existing_target,
    prepare_authoring,
    read_authoring_lease,
    restore_authoring,
    scan_committed_package,
    scan_package,
    verify_authoring,
)
from agenthicc.workflows.create_workflow.smoke import (
    SmokeCheck,
    SmokeReport,
    run_generated_workflow_smoke,
)
from agenthicc.workflows.create_workflow.state import (
    CreateWorkflowContext,
    CreateWorkflowState,
    PhaseArtifact,
)
from agenthicc.workflows.create_workflow.validation import (
    ValidationReport,
    validate_workflow_file,
)

__all__ = [
    "CreateWorkflowState",
    "CreateWorkflowContext",
    "PhaseArtifact",
    "CreateWorkflowRunner",  # run() → CreateWorkflowContext
    "CreateWorkflow",
    "CreateWorkflowParams",
    "ValidationReport",
    "validate_workflow_file",
    "validate_workflow_name",
    "make_design_tools",
    "make_generation_tools",
    "make_validation_tools",
    "make_inspection_tools",
    "make_package_check_tools",
    "make_session_tools",
    "AUTHORING_CATALOG_VERSION",
    "AuthoringSnapshotCache",
    "AuthoringSnapshot",
    "ToolAccessDecision",
    "ToolCatalogEntry",
    "build_authoring_snapshot",
    "build_tool_catalog",
    "explain_tool_access",
    "PENDING_MARKER_NAME",
    "AuthoringError",
    "AuthoringLease",
    "ExistingWorkflowTarget",
    "PackageFile",
    "PackageManifest",
    "begin_authoring",
    "canonical_workflow_path",
    "finalize_authoring",
    "inspect_existing_target",
    "prepare_authoring",
    "read_authoring_lease",
    "restore_authoring",
    "scan_committed_package",
    "scan_package",
    "verify_authoring",
    "SmokeCheck",
    "SmokeReport",
    "run_generated_workflow_smoke",
]
