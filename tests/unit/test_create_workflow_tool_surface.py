"""PRD-273: the tools and prompts create_workflow gives its authoring agent.

One test group per acceptance criterion:

1. one definition of each phase prompt, declared and sent;
2. each phase's prompt names the tools the phase carries, and only those;
3. no two inspection tools return the same payload;
4. the session tools are selected by name;
5. the generation phase can replace, delete and list inside its own package only;
6. the reference tools are still compared with the live types.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import re
from pathlib import Path

import pytest

from agenthicc.agent_tools import AGENT_TOOLS
from agenthicc.agents.plugin import ROLE_DEFAULT_ALLOWED
from agenthicc.tools.base import tool_name
from agenthicc.tools.capabilities import ToolCapability, get_tool_capabilities
from agenthicc.workflows.create_workflow import definition as definition_module
from agenthicc.workflows.create_workflow import runner as runner_module
from agenthicc.workflows.create_workflow.definition import CreateWorkflow
from agenthicc.workflows.create_workflow.inspection_tools import (
    make_inspection_tools,
    make_session_tools,
)
from agenthicc.workflows.create_workflow.prompts import PHASE_PROMPTS, PHASE_REMINDERS
from agenthicc.workflows.create_workflow.state import CreateWorkflowState
from agenthicc.workflows.create_workflow.toolsets import (
    design_toolset,
    generation_toolset,
    summary_toolset,
    validation_toolset,
)
from agenthicc.workflows.create_workflow.validation import validate_workflow_file
from agenthicc.workflows.plugin import PhaseRole, PhaseSpec
from agenthicc.workflows.create_workflow.plan import PhasePlan
from tests.workflow_templates import finalize_sample_design, write_package
from tests.unit.test_create_workflow import (
    _STRICT_RUNNER_SOURCE,
    _by_name,
    _call,
    _complete_generation,
    _prepare_authoring_lease,
    _validating_runner,
)

pytestmark = pytest.mark.unit

_PHASES: tuple[str, ...] = ("design", "generate", "validate", "summarize")
_SESSION_TOOLS: frozenset[str] = frozenset(
    {"describe_authoring_session", "explain_authoring_tool_access"}
)
_INTROSPECTION_TOOLS: frozenset[str] = frozenset(
    {
        "list_agenthicc_docs",
        "read_agenthicc_doc",
        "search_agenthicc_docs",
        "inspect_agenthicc_source",
        "search_agenthicc_source",
    }
)
_REVISION_TOOLS: frozenset[str] = frozenset({"list_files", "replace_in_file", "delete_file"})

#: ``name(`` — how every prompt writes a tool it tells the agent to call.
_CALL = re.compile(r"(?<![\w.])([a-z][a-z0-9_]*)\(")

#: Names the prompts write as calls that are not tools: code of the generated
#: workflow that the author is told to write or use. A prompt may name these in
#: any phase. Every other ``name(`` in a prompt must be a tool its phase carries.
_WORKFLOW_API: frozenset[str] = frozenset(
    {
        "build_params",
        "build_runner",
        "checkpoint_boundary",
        "checkpoint_context_from_payload",
        "checkpoint_context_to_payload",
        "checkpoint_phase_boundary",
        "current_workspace_access",
        "gate",
        "make_tools",
        "publish_phase",
        "publish_phase_annotation",
        "record_phase_transition",
        "resolve_checkpoint_topology",
        "resume",
        "run",
        "run_phase",
        "super",
        "tool",
        "tool_control",
    }
)


@dataclasses.dataclass(frozen=True)
class _PhaseTurn:
    """What the real runner handed one phase's turn."""

    sent_prompt: str
    carried: frozenset[str]
    authoring: frozenset[str]


def _named(text: str) -> set[str]:
    """Return every identifier *text* writes as a call."""
    return set(_CALL.findall(text))


def _names(tools: object) -> list[str]:
    assert isinstance(tools, list)
    return [tool_name(tool) for tool in tools]


async def _record_run(root: Path) -> dict[str, _PhaseTurn]:
    """Drive one whole authoring run and record each phase's prompt and tools."""
    runner = _validating_runner(root)
    turns: dict[str, _PhaseTurn] = {}

    async def turn(_text: str, **kwargs: object) -> None:
        phase = kwargs["phase_name"]
        prompt = kwargs["system_prompt"]
        assert isinstance(phase, str) and isinstance(prompt, str)
        carried = _names(kwargs["tools"])
        assert len(carried) == len(set(carried)), f"{phase} offers a tool twice: {carried}"
        base = set(_names(runner._base_tools(runner._declared_mode(phase))))
        # Only the design phase adds the session's own project tools.
        session_owned = base if phase == "design" else set()
        turns[phase] = _PhaseTurn(
            sent_prompt=prompt,
            carried=frozenset(carried),
            authoring=frozenset(carried) - session_owned,
        )
        tools = _by_name(kwargs["tools"])
        if "finalize_design" in tools:
            await finalize_sample_design(kwargs["tools"])
        elif "mark_generation_complete" in tools:
            await _complete_generation(kwargs["tools"])
        elif "approve_workflow" in tools:
            await _call(kwargs["tools"], "approve_workflow", "it loads")

    runner._run_turn = turn  # type: ignore[method-assign]
    ctx = await runner.run("build me a demo workflow")
    assert ctx.state is CreateWorkflowState.COMPLETE, ctx.fail_reason
    return turns


@pytest.fixture(scope="module")
def turns(tmp_path_factory: pytest.TempPathFactory) -> dict[str, _PhaseTurn]:
    """One recorded authoring run, shared by the read-only checks below."""
    return asyncio.run(_record_run(tmp_path_factory.mktemp("surface")))


def _not_carried(text: str, carried: frozenset[str]) -> set[str]:
    """Return what *text* tells the agent to call that its phase does not carry."""
    return _named(text) - carried - _WORKFLOW_API


# ── 1. one definition of each phase prompt ───────────────────────────────────


def test_every_phase_ran_and_was_recorded(turns: dict[str, _PhaseTurn]) -> None:
    assert tuple(turns) == _PHASES
    assert tuple(PHASE_PROMPTS) == _PHASES
    assert CreateWorkflow.phase_names() == list(_PHASES)


def test_the_declared_prompt_is_the_prompt_the_runner_sends(
    turns: dict[str, _PhaseTurn],
) -> None:
    for spec in CreateWorkflow.phases:
        declared = spec.system_prompt_override
        assert declared is PHASE_PROMPTS[spec.name], spec.name
        # The runner appends only the run's dynamic context after the prompt.
        sent = turns[spec.name].sent_prompt
        assert sent.startswith(declared), spec.name
        assert sent[len(declared) :].startswith("\n\n["), spec.name


def test_the_plugin_and_the_runner_hold_no_prompt_text_of_their_own() -> None:
    for module in (definition_module, runner_module):
        source = inspect.getsource(module)
        assert "You are in the" not in source, module.__name__
        assert "PHASE_PROMPTS[" in source, module.__name__


def test_no_reminder_exists_for_a_phase_without_a_transition() -> None:
    assert set(PHASE_REMINDERS) == {"design", "generate", "validate"}


# ── 2. the prompt and the tool list agree ────────────────────────────────────


def test_each_phase_carries_the_tools_its_builder_defines(
    turns: dict[str, _PhaseTurn], tmp_path: Path
) -> None:
    lease = _prepare_authoring_lease(tmp_path)
    event = asyncio.Event()
    built = {
        "design": _names(design_toolset(event, {}, PhasePlan(), asyncio.Event())),
        "generate": _names(
            generation_toolset(lease, PhasePlan(), event, {}, available_integrations=dict)
        ),
        "validate": _names(validation_toolset(lease, event, {})),
        "summarize": _names(summary_toolset()),
    }
    for phase, names in built.items():
        session = _SESSION_TOOLS if phase in {"design", "generate"} else frozenset()
        assert turns[phase].authoring == frozenset(names) | session, phase


@pytest.mark.parametrize("phase", _PHASES)
def test_a_prompt_names_only_tools_its_phase_carries(
    turns: dict[str, _PhaseTurn], phase: str
) -> None:
    text = PHASE_PROMPTS[phase] + PHASE_REMINDERS.get(phase, "")
    stray = _not_carried(text, turns[phase].carried)
    assert stray == set(), (
        f"the {phase} prompt names {sorted(stray)}: add each to the phase's tool list in "
        "toolsets.py, or to _WORKFLOW_API here if it is code the author writes, not a tool"
    )


@pytest.mark.parametrize("phase", _PHASES)
def test_a_prompt_mentions_no_tool_only_another_phase_carries(
    turns: dict[str, _PhaseTurn], phase: str
) -> None:
    # A tool can be named without parentheses ("the read_file tool"), so every
    # word that is a tool somewhere must be a tool this phase carries.
    tools_anywhere = frozenset().union(*(turn.carried for turn in turns.values())) | {
        tool_name(tool) for tool in AGENT_TOOLS
    }
    text = PHASE_PROMPTS[phase] + PHASE_REMINDERS.get(phase, "")
    words = set(re.findall(r"[a-z][a-z0-9_]*", text))
    stray = (words & tools_anywhere) - turns[phase].carried
    assert stray == set(), f"the {phase} prompt mentions tools it does not carry: {sorted(stray)}"


def test_the_workflow_api_names_are_not_tools(turns: dict[str, _PhaseTurn]) -> None:
    carried = frozenset().union(*(turn.carried for turn in turns.values()))
    assert carried.isdisjoint(_WORKFLOW_API)
    # Every exempt name is still in use; a stale entry would hide a real tool.
    prompts = "".join([*PHASE_PROMPTS.values(), *PHASE_REMINDERS.values()])
    assert _WORKFLOW_API <= _named(prompts)


@pytest.mark.parametrize("phase", _PHASES)
def test_a_prompt_names_every_authoring_tool_its_phase_carries(
    turns: dict[str, _PhaseTurn], phase: str
) -> None:
    unnamed = turns[phase].authoring - _named(PHASE_PROMPTS[phase])
    assert unnamed == set(), f"{phase} carries tools its prompt never names: {sorted(unnamed)}"


def test_the_agreement_check_catches_the_defects_it_replaces(
    turns: dict[str, _PhaseTurn],
) -> None:
    design = turns["design"].carried
    # F2: the design prompt advertised a check for a file that cannot exist yet.
    stale = PHASE_PROMPTS["design"] + " use validate_workflow_cache_contract(path) after."
    assert _not_carried(stale, design) == {"validate_workflow_cache_contract"}
    # A session built-in the phase does not carry, or a misspelt tool, is caught too.
    assert _not_carried("then run_bash(command) or list_file()", design) == {
        "run_bash",
        "list_file",
    }
    # Code of the generated workflow is not a tool and is left alone.
    assert _not_carried("call run_phase(intent=...) and build_runner()", design) == set()


def test_a_tool_is_offered_in_the_phase_where_it_can_be_used(
    turns: dict[str, _PhaseTurn],
) -> None:
    # The self-check needs files: generation has them, design never does.
    assert "validate_workflow_cache_contract" in turns["generate"].carried
    assert "validate_workflow_cache_contract" not in turns["design"].carried
    # The prompts of both phases name agenthicc's own docs and source tools.
    assert _INTROSPECTION_TOOLS <= turns["design"].carried
    assert _INTROSPECTION_TOOLS <= turns["generate"].carried
    assert turns["validate"].carried == {"read_file", "approve_workflow", "reject_workflow"}
    assert turns["summarize"].carried == frozenset()


# ── 3. no two inspection tools return the same payload ───────────────────────


async def test_no_two_inspection_tools_return_the_same_payload() -> None:
    payloads: dict[str, str] = {}
    sources: dict[str, str] = {}
    for tool in make_inspection_tools():
        assert not inspect.signature(tool).parameters, tool_name(tool)  # type: ignore[arg-type]
        result = await tool()  # type: ignore[operator]
        assert isinstance(result, dict)
        payloads[tool_name(tool)] = json.dumps(result, sort_keys=True, default=str)
        # A tool hands over source as one file or, for the template, as a package.
        source = result.get("source", result.get("files"))
        if source is not None:
            sources[tool_name(tool)] = json.dumps(source, sort_keys=True)
    assert len(set(payloads.values())) == len(payloads) == 13
    assert set(sources) >= {"show_workflow_template", "show_example_workflow"}
    assert len(set(sources.values())) == len(sources)


async def test_the_template_and_the_example_are_different_workflows() -> None:
    tools = make_inspection_tools()
    template = await _call(tools, "show_workflow_template")
    example = await _call(tools, "show_example_workflow")
    assert isinstance(template, dict) and isinstance(example, dict)
    assert "class ReleaseCheckRunner(CodePlanRunner)" in template["files"]["runner.py"]
    assert "Runner" not in str(example["source"])
    assert template["path"] != example["path"]


# ── 4. the session tools are selected by name ────────────────────────────────


def test_session_tools_come_from_their_own_factory() -> None:
    assert not inspect.signature(make_inspection_tools).parameters
    assert _SESSION_TOOLS.isdisjoint(_names(make_inspection_tools()))
    assert "[-2:]" not in inspect.getsource(runner_module)


def test_session_tools_are_exactly_the_two_named_tools(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    tools = make_inspection_tools()
    with_session = runner._with_session_tools(list(tools), phase_name="design", mode=None)
    added = with_session[len(tools) :]
    assert _names(added) == ["describe_authoring_session", "explain_authoring_tool_access"]
    assert with_session[: len(tools)] == tools


async def test_session_tools_report_the_snapshot_they_were_built_from(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    tools = make_inspection_tools()
    snapshot = runner._authoring_snapshot(phase_name="design", phase_role="auto", tools=tools)
    describe, explain = make_session_tools(snapshot)
    assert await describe() == snapshot.to_dict()  # type: ignore[operator]
    known = await explain("describe_phasespec")  # type: ignore[operator]
    unknown = await explain("no_such_tool")  # type: ignore[operator]
    assert known["ok"] is True
    assert unknown["ok"] is False and unknown["available"] is False


def test_only_design_and_generation_carry_the_session_tools(
    turns: dict[str, _PhaseTurn],
) -> None:
    for phase in _PHASES:
        expected = phase in {"design", "generate"}
        assert (_SESSION_TOOLS <= turns[phase].carried) is expected, phase
        assert _SESSION_TOOLS.isdisjoint(turns[phase].carried) is not expected, phase


# ── 5. generation can replace, delete and list inside its own package ────────


def _generation_tools(root: Path) -> list[object]:
    lease = _prepare_authoring_lease(root)
    return list(
        generation_toolset(lease, PhasePlan(), asyncio.Event(), {}, available_integrations=dict)
    )


async def test_generation_lists_edits_and_deletes_its_package(tmp_path: Path) -> None:
    tools = _generation_tools(tmp_path)
    package = tmp_path / ".agenthicc" / "workflows" / "demo"
    assert (await _call(tools, "write_file", "runner.py", "VALUE = 1\nOTHER = 1\n"))["ok"]  # type: ignore[index]
    assert (await _call(tools, "make_directory", "phases"))["ok"]  # type: ignore[index]
    assert (await _call(tools, "write_file", "phases/plan.py", "PROMPT = 'plan'\n"))["ok"]  # type: ignore[index]

    listing = await _call(tools, "list_files")
    assert isinstance(listing, dict) and listing["ok"] is True
    # The runner's pending marker is in the directory and is not an authored file.
    assert (package / ".agenthicc-pending.json").is_file()
    assert listing["files"] == [
        {"path": "phases/plan.py", "bytes": 16},
        {"path": "runner.py", "bytes": 20},
    ]
    assert listing["count"] == 2 and listing["truncated"] is False

    replaced = await _call(tools, "replace_in_file", "runner.py", "VALUE = 1", "VALUE = 2")
    assert replaced == {"ok": True, "replacements": 1, "bytes": 20}
    assert (package / "runner.py").read_text(encoding="utf-8") == "VALUE = 2\nOTHER = 1\n"

    deleted = await _call(tools, "delete_file", "phases/plan.py")
    assert deleted == {"ok": True, "path": "phases/plan.py"}
    assert not (package / "phases" / "plan.py").exists()
    after = await _call(tools, "list_files")
    assert isinstance(after, dict)
    assert [entry["path"] for entry in after["files"]] == ["runner.py"]


async def test_generation_cannot_delete_the_entry_point(tmp_path: Path) -> None:
    tools = _generation_tools(tmp_path)
    await _call(tools, "write_file", "runner.py", "VALUE = 1\n")
    result = await _call(tools, "delete_file", "runner.py")
    assert isinstance(result, dict)
    assert result["ok"] is False and result["code"] == "protected_file"
    assert (tmp_path / ".agenthicc" / "workflows" / "demo" / "runner.py").is_file()


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("../other/runner.py", "path_traversal"),
        ("phases/../../other/runner.py", "path_traversal"),
        ("{absolute}", "absolute_path"),
        (".agenthicc-pending.json", "runner_metadata"),
        ("runner.sh", "invalid_suffix"),
    ],
)
async def test_revision_tools_are_refused_outside_the_authoring_root(
    tmp_path: Path, path: str, code: str
) -> None:
    tools = _generation_tools(tmp_path)
    await _call(tools, "write_file", "runner.py", "VALUE = 1\n")
    neighbour = tmp_path / ".agenthicc" / "workflows" / "other"
    neighbour.mkdir()
    victim = neighbour / "runner.py"
    victim.write_text("VALUE = 1\n", encoding="utf-8")
    target = path.format(absolute=victim)

    for name, arguments in (
        ("replace_in_file", (target, "VALUE = 1", "VALUE = 2")),
        ("delete_file", (target,)),
    ):
        result = await _call(tools, name, *arguments)
        assert isinstance(result, dict)
        assert result["ok"] is False and result["code"] == code, (name, result)
    assert victim.read_text(encoding="utf-8") == "VALUE = 1\n"
    listing = await _call(tools, "list_files")
    assert isinstance(listing, dict)
    assert [entry["path"] for entry in listing["files"]] == ["runner.py"]


async def test_revision_tools_stop_when_the_run_no_longer_owns_the_package(
    tmp_path: Path,
) -> None:
    tools = _generation_tools(tmp_path)
    package = tmp_path / ".agenthicc" / "workflows" / "demo"
    await _call(tools, "write_file", "runner.py", "VALUE = 1\n")
    (package / ".agenthicc-pending.json").unlink()

    for name, arguments in (
        ("list_files", ()),
        ("replace_in_file", ("runner.py", "VALUE = 1", "VALUE = 2")),
        ("delete_file", ("runner.py",)),
        ("validate_workflow_cache_contract", ()),
    ):
        result = await _call(tools, name, *arguments)
        assert isinstance(result, dict) and result["ok"] is False, name
    assert (package / "runner.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_every_stateless_inspection_tool_is_read_only() -> None:
    # Generation used to filter this list down to its read-only tools; the one
    # execute-gated tool now comes from make_package_check_tools instead.
    for tool in make_inspection_tools():
        assert get_tool_capabilities(tool) == {ToolCapability.READ}, tool_name(tool)


async def test_generation_capabilities_and_self_check(tmp_path: Path) -> None:
    tools = _generation_tools(tmp_path)
    by_name = _by_name(tools)
    assert get_tool_capabilities(by_name["list_files"]) == {ToolCapability.READ}
    assert get_tool_capabilities(by_name["replace_in_file"]) == {ToolCapability.WRITE}
    assert get_tool_capabilities(by_name["delete_file"]) == {ToolCapability.WRITE}
    assert _REVISION_TOOLS <= set(by_name)

    missing = await _call(tools, "validate_workflow_cache_contract")
    assert isinstance(missing, dict) and missing["ok"] is False
    assert any("runner.py" in str(error) for error in missing["errors"])

    await _call(tools, "write_file", "runner.py", _STRICT_RUNNER_SOURCE)
    checked = await _call(tools, "validate_workflow_cache_contract")
    assert isinstance(checked, dict)
    assert checked["ok"] is True, checked["errors"]
    package = tmp_path / ".agenthicc" / "workflows" / "demo"
    assert checked["path"] == str(package)
    assert checked["phase_names"] == ["one", "two"]

    # The same package is refused once the run's pending marker is gone.
    (package / ".agenthicc-pending.json").unlink()
    disowned = await _call(tools, "validate_workflow_cache_contract")
    assert isinstance(disowned, dict) and disowned["ok"] is False
    assert "no longer owned by this run" in str(disowned["errors"])


# ── 6. the reference tools are still compared with the live types ────────────


async def test_reference_tools_match_the_live_types() -> None:
    tools = make_inspection_tools()
    phasespec = await _call(tools, "describe_phasespec")
    capabilities = await _call(tools, "list_tool_capabilities")
    roles = await _call(tools, "list_agent_roles")
    assert isinstance(phasespec, dict) and isinstance(capabilities, dict)
    assert isinstance(roles, dict)

    fields = phasespec["phasespec_fields"]
    assert [entry["name"] for entry in fields] == [f.name for f in dataclasses.fields(PhaseSpec)]
    assert all(entry["purpose"] for entry in fields)

    listed = [entry["value"] for entry in capabilities["capabilities"]]
    assert listed == [capability.value for capability in ToolCapability]
    assert all(entry["description"] for entry in capabilities["capabilities"])

    live_roles = [
        value
        for name, value in vars(PhaseRole).items()
        if not name.startswith("_") and isinstance(value, str)
    ]
    assert roles["agent_types"] == live_roles
    for role in live_roles:
        allowed = ROLE_DEFAULT_ALLOWED.get(role)
        expected = None if allowed is None else sorted(str(item.value) for item in allowed)
        assert roles["defaults"][role] == expected, role


async def test_the_template_passes_strict_authored_validation(tmp_path: Path) -> None:
    template = await _call(make_inspection_tools(), "show_workflow_template")
    assert isinstance(template, dict)
    package = tmp_path / ".agenthicc" / "workflows" / "release_check"
    assert template["path"] == ".agenthicc/workflows/release_check"
    assert template["entry_point"] == ".agenthicc/workflows/release_check/runner.py"
    write_package(package, template["files"])

    report = validate_workflow_file(
        str(package),
        expected_name="release_check",
        root=tmp_path,
        authored=True,
    )
    assert report.ok, report.render()
    assert report.warnings == ()
    assert "fail" not in report.categories.values(), report.categories
