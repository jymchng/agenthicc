"""PRD-271: a generated workflow keeps runner.py and puts each phase in its own module.

One test group per acceptance criterion:

1. no prompt, guide, example or tool output tells the author to put phases,
   tools or prompts in ``runner.py``; they describe one module per phase;
2. the generation prompt no longer prescribes chunked appends to ``runner.py``;
3. ``show_workflow_template`` returns the multi-file package, and it produces no
   layout warning;
4. ``runner.py`` remains the required entry point;
5. the layout checks run on every validation, with no flag;
6. a package that puts everything in one 4,000-line ``runner.py`` validates and
   is approved for publication, with layout warnings in its report;
7. no layout finding can make a validation result fail.

The checks themselves (:mod:`agenthicc.workflows.create_workflow.layout`) read
source text only, so most of this file runs without the import sandbox.
"""

from __future__ import annotations

import ast
import inspect
import json
import shutil
import typing
from pathlib import Path

import pytest

from agenthicc.workflows.create_workflow.inspection_tools import make_inspection_tools
from agenthicc.workflows.create_workflow.layout import (
    ENTRY_POINT,
    ENTRY_POINT_MAX_LINES,
    MODULE_MAX_LINES,
    STABLE_PROMPT_NAMES,
    LayoutFinding,
    LayoutStatus,
    check_layout,
    declared_phase_names,
    declares_custom_runner,
    layout_status,
    phase_module_path,
)
from agenthicc.workflows.create_workflow.prompts import PHASE_PROMPTS, PHASE_REMINDERS
from agenthicc.workflows.create_workflow.state import CreateWorkflowState
from agenthicc.workflows.create_workflow.template import (
    WORKFLOW_TEMPLATE_FILES,
    WORKFLOW_TEMPLATE_NAME,
)
from agenthicc.workflows.create_workflow.validation import (
    ValidationReport,
    _run_workflow_validation,
    validate_workflow_file,
)
from tests.unit.test_create_workflow import (
    _authoring_context,
    _call,
    _validating_runner,
)
from tests.workflow_templates import (
    single_file_runner_source,
    template_files,
    write_package,
    write_single_file_package,
    write_template_package,
)

pytestmark = pytest.mark.unit

_PHASES: tuple[str, ...] = ("plan", "verify", "report")
_STATUSES: frozenset[str] = frozenset({"pass", "warning"})

#: Wording that put a phase's code in ``runner.py`` or wrote that file in chunks.
_SINGLE_FILE_WORDING: tuple[str, ...] = (
    "SAME FILE",
    "IN CHUNKS",
    "append_file(runner.py",
    "runner.py chunk",
    "60-80",
    "tools.py",
    "into runner.py",
    "CACHE_CONTRACT string to runner.py",
    "CACHE_CONTRACT in runner.py",
    "Never re-write runner.py",
)


def _codes(findings: tuple[LayoutFinding, ...]) -> list[str]:
    return [finding.code for finding in findings]


def _layout_warnings(report: ValidationReport) -> list[str]:
    return [warning for warning in report.warnings if warning.startswith("layout: ")]


def _padded_single_file_runner(lines: int) -> str:
    """Return the one-``runner.py`` workflow grown to at least *lines* lines."""
    source = single_file_runner_source()
    padding: list[str] = []
    index = 0
    while len(source.splitlines()) + len(padding) < lines:
        padding.extend(
            [
                "",
                "",
                f"def _helper_{index}(value: int) -> int:",
                f'    """Padding helper {index}."""',
                f"    return value + {index}",
            ]
        )
        index += 1
    return source + "\n".join(padding) + "\n"


async def _tool_payloads() -> dict[str, dict[str, object]]:
    payloads: dict[str, dict[str, object]] = {}
    for tool in make_inspection_tools():
        result = await tool()  # type: ignore[operator]
        assert isinstance(result, dict)
        payloads[getattr(tool, "__name__", "")] = result
    return payloads


# ── 1. the instructions describe one module per phase ────────────────────────


@pytest.mark.parametrize("phase", ["design", "generate"])
def test_the_authoring_prompts_state_the_layout_contract(phase: str) -> None:
    prompt = PHASE_PROMPTS[phase]
    for required in (
        "ONE MODULE PER PHASE",
        "runner.py is the entry point and stays small",
        "phases/<phase>.py",
        "state.py",
        "contract.py",
        "PROMPT",
        "make_tools(event, data)",
        "run(runner, ctx, memory)",
        "gate(runner, ctx)",
        "never runner.py",
        "Do not define a phase prompt, a transition-tool factory, a gate or a phase body in "
        "runner.py",
    ):
        assert required in prompt, f"{phase}: {required}"


def test_no_prompt_tells_the_author_to_fill_runner_py() -> None:
    texts = {
        **PHASE_PROMPTS,
        **{f"{name} reminder": text for name, text in PHASE_REMINDERS.items()},
    }
    for name, text in texts.items():
        for wording in _SINGLE_FILE_WORDING:
            assert wording not in text, f"{name} still says {wording!r}"


async def test_no_tool_output_tells_the_author_to_fill_runner_py() -> None:
    payloads = await _tool_payloads()
    for name, payload in payloads.items():
        text = json.dumps(payload, default=str)
        for wording in _SINGLE_FILE_WORDING:
            assert wording not in text, f"{name} still says {wording!r}"

    pattern = payloads["describe_runner_pattern"]
    layout = pattern["package_layout"]
    assert isinstance(layout, dict)
    assert list(layout) == [
        "runner.py",
        "state.py",
        "contract.py",
        "phases/__init__.py",
        "phases/<phase>.py",
        "<domain>/",
    ]
    assert "No phase prompt, transition tool or gate is defined here" in str(layout["runner.py"])
    interface = pattern["phase_module_interface"]
    assert isinstance(interface, dict)
    assert list(interface) == [
        "PROMPT",
        "make_tools(event, data)",
        "run(runner, ctx, memory)",
        "gate(runner, ctx)",
    ]
    assert "never runner.py" in str(pattern["import_rule"])
    # The two large built-in runners are an API reference, not a layout to copy.
    assert "reference_implementations" not in pattern
    assert "not as a file layout to copy" in json.dumps(pattern["api_references"])

    rules = payloads["describe_prompt_cache_contract"]["authoring_rules"]
    assert isinstance(rules, list)
    assert "Declare a literal CACHE_CONTRACT in contract.py; phase modules import it." in rules
    assert "phases/<phase>.py" in str(payloads["describe_transition_tool_pattern"]["location"])


async def test_the_size_limits_quoted_to_the_author_are_the_checked_limits() -> None:
    quoted = (
        f"runner.py over {ENTRY_POINT_MAX_LINES} lines, or any file over {MODULE_MAX_LINES} lines"
    )
    assert (ENTRY_POINT_MAX_LINES, MODULE_MAX_LINES) == (600, 800)
    for phase in ("design", "generate"):
        # The prompts wrap their text; compare without the line breaks.
        assert quoted in " ".join(PHASE_PROMPTS[phase].split()), phase
    pattern = (await _tool_payloads())["describe_runner_pattern"]
    assert quoted in str(pattern["layout_validation"])
    assert "never fails validation" in str(pattern["layout_validation"])


# ── 2. generation writes whole modules, not chunks of runner.py ──────────────


def test_the_generation_prompt_prescribes_whole_modules_in_order() -> None:
    prompt = PHASE_PROMPTS["generate"]
    assert "WRITE THE PACKAGE ONE MODULE AT A TIME" in prompt
    steps = [
        "write state.py, then contract.py",
        "write phases/__init__.py with a docstring, then one phase module at a time",
        "write runner.py last",
    ]
    positions = [prompt.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "an interrupted generation leaves whole modules on disk" in prompt
    # append_file stays a tool of the phase; it is the fallback for one long
    # definition in any file, not the procedure for writing runner.py.
    assert "continue with append_file(path, content)" in prompt
    assert "runner.py, content" not in prompt


def test_the_generation_reminder_continues_with_the_next_module() -> None:
    reminder = PHASE_REMINDERS["generate"]
    assert "one module per write_file(path, content)" in reminder
    assert "write the next missing one" in reminder
    assert "Write runner.py last" in reminder
    assert "runner.py, content" not in reminder


def test_the_other_prompts_call_layout_warnings_advice() -> None:
    assert "`layout` warnings are advice" in PHASE_PROMPTS["generate"]
    validate = PHASE_PROMPTS["validate"]
    assert "A warning is advice and never fails the report" in validate
    assert "You may approve a package that has warnings" in validate


# ── 3. the template is the multi-file package ────────────────────────────────


async def test_show_workflow_template_returns_the_multi_file_package() -> None:
    template = await _call(make_inspection_tools(), "show_workflow_template")
    assert isinstance(template, dict)
    assert "source" not in template
    files = template["files"]
    assert isinstance(files, dict)
    assert files == dict(WORKFLOW_TEMPLATE_FILES)
    assert template["path"] == f".agenthicc/workflows/{WORKFLOW_TEMPLATE_NAME}"
    assert template["entry_point"] == f".agenthicc/workflows/{WORKFLOW_TEMPLATE_NAME}/runner.py"
    # The order to write them: shared modules, one phase at a time, runner.py last.
    assert template["write_order"] == [
        "state.py",
        "contract.py",
        "phases/__init__.py",
        "phases/plan.py",
        "phases/verify.py",
        "phases/report.py",
        "runner.py",
    ]
    assert list(files) == template["write_order"]
    assert all(isinstance(source, str) and source.strip() for source in files.values())


def test_each_template_phase_module_exports_the_interface() -> None:
    files = dict(WORKFLOW_TEMPLATE_FILES)
    assert declared_phase_names(files) == _PHASES
    exported: dict[str, set[str]] = {}
    for phase in _PHASES:
        module = ast.parse(files[phase_module_path(phase)])
        names = {
            node.name
            for node in module.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        names |= {
            target.id
            for node in module.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        exported[phase] = names
        assert {"PROMPT", "run"} <= names, phase
    assert "make_tools" in exported["plan"] and "make_tools" in exported["verify"]
    # A phase that ends without a tool call has no transition tools.
    assert "make_tools" not in exported["report"]
    # The gate is optional: only the phase that has one defines it.
    assert [phase for phase in _PHASES if "gate" in exported[phase]] == ["verify"]


def test_template_phase_modules_never_import_the_runner() -> None:
    for relative, source in WORKFLOW_TEMPLATE_FILES.items():
        if relative == ENTRY_POINT:
            continue
        for node in ast.walk(ast.parse(source)):
            # A relative import: one from inside the workflow's own package.
            if isinstance(node, ast.ImportFrom) and node.level > 0:
                assert (node.module or "").split(".")[-1] != "runner", relative
                assert all(alias.name != "runner" for alias in node.names), relative


def test_the_template_runner_holds_no_phase_code() -> None:
    runner = WORKFLOW_TEMPLATE_FILES[ENTRY_POINT]
    assert "You are in the" not in runner
    assert "tool_control" not in runner
    assert "CACHE_CONTRACT =" not in runner and "from .contract" not in runner
    assert "system_prompt_override=plan.PROMPT" in runner
    assert "return await plan.run(self, ctx, memory)" in runner
    assert "while not state.is_terminal" in runner and "match state:" in runner


def test_the_template_produces_no_layout_finding_and_stays_small() -> None:
    files = dict(WORKFLOW_TEMPLATE_FILES)
    findings = check_layout(
        files,
        phase_names=declared_phase_names(files),
        custom_runner=declares_custom_runner(files),
        package=True,
    )
    assert findings == ()
    lengths = {relative: len(source.splitlines()) for relative, source in files.items()}
    assert lengths[ENTRY_POINT] < ENTRY_POINT_MAX_LINES
    assert max(lengths.values()) == lengths[ENTRY_POINT]
    assert all(
        length < MODULE_MAX_LINES for relative, length in lengths.items() if relative != ENTRY_POINT
    )


def test_the_template_validates_with_no_warning(tmp_path: Path) -> None:
    package = write_template_package(tmp_path / ".agenthicc" / "workflows" / "release_check")
    report = validate_workflow_file(
        str(package),
        expected_name="release_check",
        root=tmp_path,
        strict_cache_contract=True,
        authored=True,
    )
    assert report.ok, report.render()
    assert report.warnings == (), report.render()
    assert report.phase_names == _PHASES
    assert report.categories["layout"] == "pass"
    assert report.evidence["layout"] == []
    assert report.evidence["source_file_count"] == len(WORKFLOW_TEMPLATE_FILES)
    assert "fail" not in report.categories.values(), report.categories


# ── 4. runner.py is still the required entry point ───────────────────────────


def test_a_package_without_runner_py_is_still_an_error(tmp_path: Path) -> None:
    files = template_files()
    del files[ENTRY_POINT]
    package = write_package(tmp_path / "release_check", files)

    report = validate_workflow_file(str(package), expected_name="release_check", root=tmp_path)

    assert not report.ok
    assert any("has no runner.py workflow entry point" in error for error in report.errors)
    assert report.categories["manifest"] == "fail"
    # The entry-point rule is an error of its own, not a layout finding.
    assert "layout" not in report.categories
    assert _layout_warnings(report) == []


# ── the layout checks, on source text ────────────────────────────────────────


def test_a_phase_without_a_module_is_named_with_its_expected_file() -> None:
    files = template_files()
    del files["phases/verify.py"]
    findings = check_layout(files, phase_names=_PHASES, custom_runner=True, package=True)
    assert _codes(findings) == ["phase_module_missing"]
    (finding,) = findings
    assert finding.path == "phases/verify.py"
    assert finding.render() == (
        "layout: phase 'verify' has no module of its own; expected phases/verify.py "
        "(PROMPT, make_tools, run)."
    )
    assert finding.to_evidence() == {"code": "phase_module_missing", "path": "phases/verify.py"}


def test_a_phase_module_without_run_is_reported_as_incomplete() -> None:
    files = template_files([("async def run(runner", "async def run_phase_body(runner")])
    findings = check_layout(files, phase_names=_PHASES, custom_runner=True, package=True)
    assert _codes(findings) == ["phase_module_incomplete"] * 3
    assert [finding.path for finding in findings] == [phase_module_path(name) for name in _PHASES]
    assert "defines no run(runner, ctx, memory)" in findings[0].message
    assert "'plan'" in findings[0].message


@pytest.mark.parametrize(
    ("phase_name", "expected"),
    [
        ("plan", "phases/plan.py"),
        ("verify_script", "phases/verify_script.py"),
        ("fact-check", "phases/fact_check.py"),
        (" draft ", "phases/draft.py"),
        ("2nd_pass", "phases/_2nd_pass.py"),
    ],
)
def test_phase_module_path_is_an_importable_module_name(phase_name: str, expected: str) -> None:
    assert phase_module_path(phase_name) == expected


def test_the_single_file_runner_draws_every_kind_of_finding() -> None:
    files = {ENTRY_POINT: single_file_runner_source()}
    findings = check_layout(files, phase_names=_PHASES, custom_runner=True, package=True)
    assert _codes(findings) == [
        "phase_module_missing",
        "phase_module_missing",
        "phase_module_missing",
        "runner_defines_phase_prompts",
        "runner_defines_transition_tools",
        "file_too_large",
    ]
    by_code = {finding.code: finding.message for finding in findings}
    # Each finding names the definitions to move.
    assert (
        "the system_prompt in ReleaseCheckRunner._plan()" in by_code["runner_defines_phase_prompts"]
    )
    assert (
        "the system_prompt_override of PhaseSpec 'verify'"
        in by_code["runner_defines_phase_prompts"]
    )
    assert "move each to its phase module as PROMPT" in by_code["runner_defines_phase_prompts"]
    assert (
        "2 transition-tool factories (_make_plan_tools, _make_verify_tools)"
        in (by_code["runner_defines_transition_tools"])
    )
    assert "make_tools(event, data)" in by_code["runner_defines_transition_tools"]
    assert by_code["file_too_large"].startswith(
        f"runner.py is {len(files[ENTRY_POINT].splitlines())} lines"
    )
    assert (
        "its largest definitions are ReleaseCheckRunner._checkpoint_boundary ("
        in (by_code["file_too_large"])
    )
    assert all(finding.path == ENTRY_POINT for finding in findings[3:])
    assert all(finding.render() == f"layout: {finding.message}" for finding in findings)


def test_prompt_text_in_runner_py_is_found_however_it_is_written() -> None:
    runner = '''
from . import phases

CACHE_CONTRACT = """Stable policy text that stays where it is.""".strip()
PROMPT_VERSION = "v2"
PLAN_PROMPT = "You are in the PLAN phase. " + "Call submit_plan(summary)."
_PHASE_PROMPTS: dict[str, str] = {"verify": "You are in the VERIFY phase."}
REPORT_PROMPT = phases.report.PROMPT


class Runner:
    SUMMARY_PROMPT = ("You are in the SUMMARY phase.")

    async def _plan(self, ctx):
        await self.run_phase(system_prompt="You are in the PLAN phase again.")

    async def _verify(self, ctx):
        await self.run_phase(system_prompt=phases.verify.PROMPT)


phases_list = [
    PhaseSpec(name="plan", system_prompt_override="You are in the PLAN phase."),
    PhaseSpec(name="verify", system_prompt_override=phases.verify.PROMPT),
]
'''
    (finding,) = check_layout(
        {ENTRY_POINT: runner}, phase_names=(), custom_runner=True, package=True
    )
    assert finding.code == "runner_defines_phase_prompts"
    assert finding.message == (
        "runner.py writes out 5 phase prompts (PLAN_PROMPT, _PHASE_PROMPTS, "
        "Runner.SUMMARY_PROMPT, the system_prompt in Runner._plan(), the "
        "system_prompt_override of PhaseSpec 'plan'); move each to its phase module as PROMPT "
        "and refer to it from there."
    )
    # Stable text is not a phase prompt, and neither is a reference to a module's PROMPT.
    assert STABLE_PROMPT_NAMES >= {"CACHE_CONTRACT"}
    for untouched in ("CACHE_CONTRACT", "PROMPT_VERSION", "REPORT_PROMPT", "Runner._verify"):
        assert untouched not in finding.message


def test_transition_tool_factories_and_gates_in_runner_py_are_named() -> None:
    runner = """
from agenthicc.tools.capabilities import tool_control as control
from agenthicc.tools import capabilities


def _make_plan_tools(event, data):
    @control
    @tool()
    async def submit_plan(summary: str):
        return record_phase_transition(event, data, outcome="planned", summary=summary)

    return [submit_plan]


def _make_search_tools():
    @tool()
    async def search(query: str):
        return {}

    return [search]


class Runner:
    def _verify_tools(self, event, data):
        @capabilities.tool_control
        @tool()
        async def passed(summary: str):
            return record_phase_transition(event, data, outcome="passed", summary=summary)

        return [passed]

    def _gate_assets(self, ctx):
        return ""

    def _record_gate(self, ctx):
        return None

    def _delegate(self, ctx):
        return None


def gate(runner, ctx):
    return ""


def navigate(ctx):
    return ""
"""
    findings = check_layout({ENTRY_POINT: runner}, phase_names=(), custom_runner=True, package=True)
    assert _codes(findings) == ["runner_defines_transition_tools", "runner_defines_gates"]
    tools, gates = findings
    assert "2 transition-tool factories (_make_plan_tools, Runner._verify_tools)" in tools.message
    assert "_make_search_tools" not in tools.message
    assert "3 gates (gate, Runner._gate_assets, Runner._record_gate)" in gates.message
    assert "gate(runner, ctx), or to a shared module when several phases use it" in gates.message
    assert "navigate" not in gates.message and "_delegate" not in gates.message


def test_a_long_list_of_definitions_is_counted_not_dumped() -> None:
    gates = "\n".join(f"def _gate_{index}(ctx):\n    return ''\n" for index in range(12))
    (finding,) = check_layout(
        {ENTRY_POINT: gates}, phase_names=(), custom_runner=True, package=True
    )
    assert finding.message.startswith("runner.py defines 12 gates (_gate_0, ")
    assert "_gate_7 and 4 more)" in finding.message
    assert "_gate_8" not in finding.message


@pytest.mark.parametrize(
    ("relative", "lines", "package", "expected"),
    [
        ("runner.py", ENTRY_POINT_MAX_LINES, True, False),
        ("runner.py", ENTRY_POINT_MAX_LINES + 1, True, True),
        ("tools.py", MODULE_MAX_LINES, True, False),
        ("tools.py", MODULE_MAX_LINES + 1, True, True),
        ("phases/plan.py", MODULE_MAX_LINES + 1, True, True),
        # A single-file workflow is one module: the general limit applies to it.
        ("release_check.py", MODULE_MAX_LINES, False, False),
        ("release_check.py", MODULE_MAX_LINES + 1, False, True),
        ("runner.py", MODULE_MAX_LINES, False, False),
    ],
)
def test_a_file_is_reported_only_past_its_limit(
    relative: str, lines: int, package: bool, expected: bool
) -> None:
    source = "\n".join(f"VALUE_{index} = {index}" for index in range(lines)) + "\n"
    assert len(source.splitlines()) == lines
    findings = check_layout(
        {relative: source}, phase_names=(), custom_runner=False, package=package
    )
    assert _codes(findings) == (["file_too_large"] if expected else [])
    if expected:
        assert findings[0].path == relative
        assert findings[0].message.startswith(f"{relative} is {lines:,} lines (")


def test_a_large_file_names_its_largest_definitions() -> None:
    body = "\n".join(f"    step_{index} = {index}" for index in range(300))
    source = (
        f"def long_function():\n{body}\n\n\n"
        f"class Thing:\n    def long_method(self):\n{body.replace('    ', '        ')}\n\n"
        f"    def short_method(self):\n        return 1\n\n\n"
        "TABLE = {\n" + "\n".join(f'    "{index}": {index},' for index in range(250)) + "\n}\n"
    )
    (finding,) = check_layout({"big.py": source}, phase_names=(), custom_runner=False, package=True)
    assert finding.message.endswith(
        "its largest definitions are long_function (301 lines), Thing.long_method (301 lines), "
        "TABLE (252 lines)."
    )


def test_the_entry_point_is_listed_before_the_other_large_files() -> None:
    big = "\n".join(f"VALUE_{index} = {index}" for index in range(MODULE_MAX_LINES + 5)) + "\n"
    findings = check_layout(
        {"a_module.py": big, "runner.py": big, "z_module.py": big},
        phase_names=(),
        custom_runner=False,
        package=True,
    )
    assert [finding.path for finding in findings] == ["runner.py", "a_module.py", "z_module.py"]
    assert "the entry point is easier to repair and review under 600 lines" in findings[0].message
    assert "a module is easier to repair and review under 800 lines" in findings[1].message


def test_a_declarative_workflow_is_only_checked_for_size() -> None:
    # The generic runner drives its phases: there is no per-phase code to move.
    source = (
        "class Review(WorkflowPlugin):\n"
        '    phases = [PhaseSpec(name="draft", system_prompt_override="You are in DRAFT."),\n'
        '              PhaseSpec(name="review")]\n'
    )
    files = {ENTRY_POINT: source}
    assert declared_phase_names(files) == ("draft", "review")
    assert declares_custom_runner(files) is False
    assert (
        check_layout(files, phase_names=("draft", "review"), custom_runner=False, package=True)
        == ()
    )


def test_a_single_file_workflow_is_only_checked_for_size() -> None:
    files = {"release_check.py": single_file_runner_source()}
    assert check_layout(files, phase_names=_PHASES, custom_runner=True, package=False) == ()


def test_the_static_readers_find_phases_and_a_custom_runner() -> None:
    files = dict(WORKFLOW_TEMPLATE_FILES)
    assert declared_phase_names(files) == _PHASES
    assert declares_custom_runner(files) is True
    assert declared_phase_names({"a.py": 'PhaseSpec("one")\nplugin.PhaseSpec(name="two")\n'}) == (
        "one",
        "two",
    )
    assert declared_phase_names({"a.py": "PhaseSpec(name=computed)\n"}) == ()


def test_a_file_that_does_not_parse_is_left_to_the_syntax_check() -> None:
    files = {ENTRY_POINT: "def broken(:\n", "phases/plan.py": "also broken (\n"}
    assert declared_phase_names(files) == ()
    assert declares_custom_runner(files) is False
    assert check_layout(files, phase_names=("plan",), custom_runner=True, package=True) == ()


# ── 5. the layout is checked on every validation, with no flag ───────────────


def test_no_argument_turns_the_layout_check_on_or_off() -> None:
    for function in (validate_workflow_file, check_layout):
        parameters = inspect.signature(function).parameters
        assert not [name for name in parameters if "layout" in name or "lenient" in name]


@pytest.mark.parametrize("strict", [False, True])
def test_every_validation_reports_the_layout(tmp_path: Path, strict: bool) -> None:
    package = write_single_file_package(tmp_path / "release_check")
    report = validate_workflow_file(
        str(package), expected_name="release_check", root=tmp_path, strict_cache_contract=strict
    )
    assert report.ok, report.render()
    assert report.categories["layout"] == "warning"
    assert len(_layout_warnings(report)) == 6


@pytest.mark.parametrize(
    ("single_file", "expected", "count"), [(False, "pass", 0), (True, "warning", 6)]
)
def test_the_static_only_validation_reports_the_layout_too(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    single_file: bool,
    expected: str,
    count: int,
) -> None:
    # Without Bubblewrap nothing is imported; the phases are read from the source.
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    writer = write_single_file_package if single_file else write_template_package
    package = writer(tmp_path / "release_check")

    report = validate_workflow_file(str(package), expected_name="release_check", root=tmp_path)

    assert report.validation == "static_only"
    assert report.ok, report.render()
    assert report.categories["layout"] == expected
    assert len(_layout_warnings(report)) == count
    assert len(report.evidence["layout"]) == count  # type: ignore[arg-type]


def test_a_single_file_workflow_reports_a_layout_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    path = tmp_path / "release_check.py"
    path.write_text(single_file_runner_source(), encoding="utf-8")
    report = validate_workflow_file(str(path), expected_name="release_check", root=tmp_path)
    assert report.ok, report.render()
    assert report.categories["layout"] == "pass"
    assert report.warnings == ()


# ── 6. one 4,000-line runner.py validates and is approved ────────────────────


def test_a_4000_line_runner_validates_with_layout_warnings(tmp_path: Path) -> None:
    source = _padded_single_file_runner(4_000)
    line_count = len(source.splitlines())
    assert line_count >= 4_000
    package = write_package(
        tmp_path / ".agenthicc" / "workflows" / "release_check", {ENTRY_POINT: source}
    )

    # The whole strict, authored contract, run in this process. The sandbox adds
    # only a subprocess around the same function, with a 12-second wall-clock
    # bound that a loaded host can exceed on a file this size; the sandboxed
    # path is exercised by test_every_validation_reports_the_layout.
    report = _run_workflow_validation(
        str(package),
        base=tmp_path,
        expected_name="release_check",
        strict_cache_contract=True,
        authored=True,
    )

    assert report.ok, report.render()
    assert report.errors == ()
    assert report.categories["result"] == "pass"
    assert report.categories["layout"] == "warning"
    assert "fail" not in report.categories.values(), report.categories
    warnings = _layout_warnings(report)
    assert list(report.warnings) == warnings  # the layout is all it warns about
    assert [item["code"] for item in report.evidence["layout"]] == [  # type: ignore[union-attr]
        "phase_module_missing",
        "phase_module_missing",
        "phase_module_missing",
        "runner_defines_phase_prompts",
        "runner_defines_transition_tools",
        "file_too_large",
    ]
    assert f"layout: runner.py is {line_count:,} lines" in warnings[-1]

    rendered = report.render()
    assert "result: PASS" in rendered
    assert "layout=warning" in rendered
    assert f"warnings ({len(warnings)}):" in rendered
    assert "errors (" not in rendered


async def test_a_package_with_layout_warnings_is_approved_and_staged(tmp_path: Path) -> None:
    # The authoring runner's own validation phase, on a one-runner.py package.
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "approve_workflow", "accepted with layout warnings")

    runner._run_turn = turn  # type: ignore[method-assign]

    assert await runner._validate(ctx) is CreateWorkflowState.SUMMARIZE, ctx.validation_report
    metadata = ctx.artifacts["validate"].metadata
    assert metadata["ok"] is True
    assert metadata["errors"] == []
    warnings = metadata["warnings"]
    assert isinstance(warnings, list) and warnings
    assert all(str(warning).startswith("layout: ") for warning in warnings)
    categories = ctx.validation_evidence["categories"]
    assert isinstance(categories, dict)
    assert categories["layout"] == "warning"
    assert categories["result"] == "pass"
    # The approved candidate is sealed for publication with the warning on record.
    assert ctx.publication["status"] == "staged"
    assert ctx.publication["validation_categories"]["layout"] == "warning"  # type: ignore[index]
    assert "layout=warning" in ctx.validation_report


# ── 7. no layout finding can make a validation result fail ───────────────────


def test_the_layout_category_has_exactly_two_statuses() -> None:
    assert frozenset(typing.get_args(LayoutStatus)) == _STATUSES
    assert layout_status(()) == "pass"
    finding = LayoutFinding("file_too_large", "runner.py", "runner.py is long.")
    assert layout_status((finding,)) == "warning"
    assert layout_status((finding,) * 40) == "warning"


@pytest.mark.parametrize(
    "case",
    [
        "template",
        "single_file",
        "undeclared_phase_module",
        "large_module",
        "single_file_with_a_contract_error",
    ],
)
def test_the_layout_category_is_only_ever_pass_or_warning(tmp_path: Path, case: str) -> None:
    package = tmp_path / "release_check"
    expected_ok = True
    expected_layout = "warning"
    if case == "template":
        write_template_package(package)
        expected_layout = "pass"
    elif case == "single_file":
        write_single_file_package(package)
    elif case == "undeclared_phase_module":
        # A fourth declared phase with no module of its own.
        write_template_package(
            package,
            [
                (
                    "            system_prompt_override=report.PROMPT,\n        ),\n",
                    "            system_prompt_override=report.PROMPT,\n        ),\n"
                    '        PhaseSpec(name="archive", max_turns=1),\n',
                )
            ],
        )
    elif case == "large_module":
        files = template_files()
        files["notes.py"] = '"""Notes."""\n' + "\n".join(
            f"NOTE_{index} = {index}" for index in range(MODULE_MAX_LINES + 1)
        )
        write_package(package, files)
    else:
        write_single_file_package(
            package,
            [
                (
                    '    description = "Plan release checks, run them, then report."',
                    '    description = ""',
                )
            ],
        )
        expected_ok = False

    report = validate_workflow_file(
        str(package), expected_name="release_check", root=tmp_path, strict_cache_contract=True
    )

    assert report.categories["layout"] in _STATUSES
    assert report.categories["layout"] == expected_layout, report.render()
    assert report.ok is expected_ok, report.render()
    # The result follows the errors alone, and no error is a layout finding.
    assert report.ok is (not report.errors)
    assert report.categories["result"] == ("pass" if report.ok else "fail")
    assert not [error for error in report.errors if "layout" in error.lower()]
    layout = _layout_warnings(report)
    assert bool(layout) is (expected_layout == "warning")
    assert len(layout) == len(report.evidence["layout"])  # type: ignore[arg-type]
    if case == "undeclared_phase_module":
        assert layout == [
            "layout: phase 'archive' has no module of its own; expected phases/archive.py "
            "(PROMPT, make_tools, run)."
        ]
    if case == "large_module":
        assert len(layout) == 1 and layout[0].startswith("layout: notes.py is 802 lines")
    if not expected_ok:
        # A failing report still lists the layout as advice, after its errors.
        rendered = report.render()
        assert rendered.index("errors (") < rendered.index("warnings (")
        assert report.categories["plugin"] == "fail"
