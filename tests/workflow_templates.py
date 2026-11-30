"""The workflow packages the create_workflow tests write to disk.

``write_template_package`` writes the multi-file package that
``show_workflow_template()`` returns: one module per phase (PRD-271).

``single_file_runner_source`` returns the same ``release_check`` workflow as one
``runner.py``. That is the layout generated workflows had before PRD-271 and the
layout hand-written and already-published workflows still have, so it must keep
validating, loading and running; it now also draws the layout warnings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType

from agenthicc.workflows.create_workflow.template import WORKFLOW_TEMPLATE_FILES
from agenthicc.workflows.loader import open_python_workflow_modules

#: The pre-PRD-271 layout: the whole workflow in one ``runner.py``.
SINGLE_FILE_RUNNER: Path = (
    Path(__file__).parent
    / "fixtures"
    / "create_workflow"
    / "single_file_release_check"
    / "runner.py"
)


def write_package(package: Path, files: Mapping[str, str]) -> Path:
    """Write *files* (package-relative path → source) into *package* and return it."""
    for relative, source in files.items():
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
    return package


def template_files(edits: Sequence[tuple[str, str]] = ()) -> dict[str, str]:
    """Return the template's files with each ``(old, new)`` edit applied.

    An edit replaces every occurrence of ``old`` in every file. ``old`` must
    occur somewhere, so a test that edits the template fails when the template
    stops containing the text it edits.
    """
    files = dict(WORKFLOW_TEMPLATE_FILES)
    for old, new in edits:
        assert any(old in source for source in files.values()), (
            f"the template no longer contains: {old!r}"
        )
        files = {relative: source.replace(old, new) for relative, source in files.items()}
    return files


def write_template_package(package: Path, edits: Sequence[tuple[str, str]] = ()) -> Path:
    """Write the template into *package*, with *edits* applied, and return it."""
    return write_package(package, template_files(edits))


def single_file_runner_source() -> str:
    """Return the ``release_check`` workflow written as one ``runner.py``."""
    return SINGLE_FILE_RUNNER.read_text(encoding="utf-8")


def write_single_file_package(package: Path, edits: Sequence[tuple[str, str]] = ()) -> Path:
    """Write the one-``runner.py`` workflow into *package* and return it."""
    source = single_file_runner_source()
    for old, new in edits:
        assert old in source, f"the single-file runner no longer contains: {old!r}"
        source = source.replace(old, new)
    return write_package(package, {"runner.py": source})


def load_runner_module(package: Path) -> ModuleType:
    """Import a workflow package the way the loader does and return its runner module.

    The temporary package name is dropped from ``sys.modules`` afterwards, as
    the loader does; the returned module and its classes stay usable.
    """
    with open_python_workflow_modules(package) as modules:
        return modules[-1]


def design_plan_calls(
    phases: Sequence[str],
    workflow_name: str,
    summary: str,
    fields: Mapping[str, Mapping[str, object]] | None = None,
) -> list[tuple[str, dict[str, object]]]:
    """The design-phase tool calls that build a linear plan and finalize it (PRD-272).

    Each phase leads to the next through its ``done`` outcome, and the last phase
    ends the workflow, so the plan passes the checks ``finalize_design`` applies.
    *fields* adds ``add_phase`` arguments (``max_turns``, ``mode``, ...) per phase.
    """
    calls: list[tuple[str, dict[str, object]]] = [
        (
            "add_phase",
            {"name": name, "objective": f"Do the {name} work.", **(fields or {}).get(name, {})},
        )
        for name in phases
    ]
    calls.extend(
        ("set_transition", {"phase": source, "outcome": "done", "target": target})
        for source, target in zip(phases, phases[1:], strict=False)
    )
    calls.append(("finalize_design", {"summary": summary, "workflow_name": workflow_name}))
    return calls


async def finalize_sample_design(
    tools: Sequence[object],
    *,
    phases: Sequence[str] = ("one", "two"),
    workflow_name: str = "demo",
    summary: str = "the design",
    fields: Mapping[str, Mapping[str, object]] | None = None,
) -> object:
    """Build a linear phase plan with the design tools in *tools*, then finalize it.

    Returns the result of ``finalize_design``.
    """
    from agenthicc.tools.base import tool_name

    by_name = {tool_name(tool): tool for tool in tools}
    result: object = None
    for name, arguments in design_plan_calls(phases, workflow_name, summary, fields):
        function = by_name[name]
        assert callable(function)
        result = await function(**arguments)
        assert isinstance(result, dict) and (
            result.get("ok") is True or name == "finalize_design"
        ), (
            name,
            result,
        )
    return result
