"""The one definition of each create_workflow phase's authoring tool list (PRD-273).

``CreateWorkflowRunner`` builds every phase turn's tools from the four
functions here and from nowhere else, so the tools a phase carries and the
tools its prompt names (:mod:`agenthicc.workflows.create_workflow.prompts`)
can be compared directly:
``tests/unit/test_create_workflow_tool_surface.py`` fails when a prompt names
a tool its phase does not carry, or a phase carries an authoring tool its
prompt does not name.

What each phase's agent can call:

==========  =================================================================
design      the reference tools, agenthicc's own docs and source, the
            phase-plan editors, and the design transitions (the runner adds
            the session's project tools)
generate    the reference tools, agenthicc's own docs and source, the
            package-scoped file tools, the package self-check, and the
            generation handoff
validate    a package-scoped reader and the two verdict tools
summarize   nothing
==========  =================================================================

The runner appends the two session-snapshot tools
(:func:`~agenthicc.workflows.create_workflow.inspection_tools.make_session_tools`)
to the design and generation lists, because their snapshot is built from the
list itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from agenthicc.workflows.authoring.scoped_tools import (
    make_scoped_editor_tools,
    make_scoped_reader_tools,
)
from agenthicc.workflows.create_workflow.authoring import (
    _MAX_FILE_BYTES,
    _MAX_FILES,
    verify_authoring,
)
from agenthicc.workflows.create_workflow.inspection_tools import (
    make_inspection_tools,
    make_package_check_tools,
)
from agenthicc.workflows.create_workflow.phase_tools import (
    make_design_tools,
    make_generation_tools,
    make_validation_tools,
)

if TYPE_CHECKING:
    from agenthicc.tools.base import ToolLike
    from agenthicc.workflows.create_workflow.authoring import AuthoringLease
    from agenthicc.workflows.create_workflow.plan import PhasePlan

__all__ = [
    "design_toolset",
    "generation_toolset",
    "summary_toolset",
    "validation_toolset",
]

#: File suffixes the package-scoped tools may read or write.
_PACKAGE_SUFFIXES: frozenset[str] = frozenset(
    {".py", ".md", ".txt", ".json", ".toml", ".yaml", ".yml"}
)

#: The package file the loader requires; the author may rewrite but not delete it.
_ENTRY_POINT: str = "runner.py"


def _reference_tools() -> list[ToolLike]:
    """Return the read-only tools the design and generation phases both carry.

    The five ``*_agenthicc_*`` tools are named explicitly: a create_workflow
    turn offers its model only the tools in its list, so the session's
    built-in registry does not supply them.
    """
    from agenthicc.tools.introspect.agent_tools import INTROSPECT_AGENT_TOOLS

    # lauren-ai's @tool() leaves these typed as plain functions, which mypy does
    # not accept as Callable; catalog.py casts the same registry the same way.
    return [*make_inspection_tools(), *cast("Iterable[ToolLike]", INTROSPECT_AGENT_TOOLS)]


def design_toolset(
    design_event: asyncio.Event,
    design_data: dict[str, object],
    plan: PhasePlan,
    exit_event: asyncio.Event,
) -> list[ToolLike]:
    """Return the design phase's authoring tools: reference tools, plan editors, transitions."""
    return [
        *_reference_tools(),
        *make_design_tools(design_event, design_data, plan, exit_event=exit_event),
    ]


def generation_toolset(
    lease: AuthoringLease,
    plan: PhasePlan,
    generate_event: asyncio.Event,
    generate_data: dict[str, object],
    *,
    available_integrations: Callable[[], Mapping[str, object]],
) -> list[ToolLike]:
    """Return the generation phase's tools, every file tool bound to *lease*.

    The file tools create, read, list, edit and delete only inside the run's
    own pending package, and each call rechecks that the run still owns it.
    """
    return [
        *_reference_tools(),
        *make_scoped_editor_tools(
            Path(lease.target_path),
            suffixes=_PACKAGE_SUFFIXES,
            max_file_bytes=_MAX_FILE_BYTES,
            max_files=_MAX_FILES,
            protected=frozenset({_ENTRY_POINT}),
            verify_owner=partial(verify_authoring, lease),
        ),
        *make_package_check_tools(lease, plan, available_integrations),
        *make_generation_tools(generate_event, generate_data, lease),
    ]


def validation_toolset(
    lease: AuthoringLease,
    validate_event: asyncio.Event,
    validate_data: dict[str, object],
) -> list[ToolLike]:
    """Return the validation phase's tools: a scoped reader and the two verdicts."""
    return [
        *make_scoped_reader_tools(
            Path(lease.target_path),
            suffixes=_PACKAGE_SUFFIXES,
            max_file_bytes=_MAX_FILE_BYTES,
            verify_owner=partial(verify_authoring, lease),
        ),
        *make_validation_tools(validate_event, validate_data),
    ]


def summary_toolset() -> list[ToolLike]:
    """Return the summary phase's tools: none, it only reports."""
    return []
