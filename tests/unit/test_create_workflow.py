"""Unit tests for the create_workflow meta-workflow.

Covers, in order:

* :mod:`state` — terminality, artefacts, context bookkeeping
* :mod:`phase_tools` — the tool-call-only transition contract
* :mod:`inspection_tools` — the read-only authoring-surface tools
* :mod:`validation` — deterministic import-and-check of a generated file
* :mod:`definition` — the plugin metadata and params
* :mod:`runner` — the outer state machine and every phase method
"""

from __future__ import annotations

from types import MappingProxyType
from agenthicc.tools.surface import ToolSurface, ToolSurfaceHolder
from agenthicc.runners.reload import SurfaceHolder
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agenthicc.config import AgenthiccConfig
from agenthicc.tools.capabilities import ToolCapability, get_tool_capabilities
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.runtime.mode_manager import ModeManager
from agenthicc.workflows.config import WorkflowConfig
from agenthicc.workflows.authoring.budget import RepairBudget
from agenthicc.workflows.create_workflow.authoring import AuthoringLease, PackageManifest
from agenthicc.workflows.create_workflow.definition import CreateWorkflow, CreateWorkflowParams
from agenthicc.workflows.create_workflow.inspection_tools import (
    make_inspection_tools,
    make_package_check_tools,
)
from agenthicc.workflows.create_workflow.phase_tools import (
    _transition_failure,
    make_design_tools,
    make_generation_tools,
    make_validation_tools,
    validate_workflow_name,
)
from agenthicc.workflows.create_workflow.plan import PhasePlan
from agenthicc.workflows.create_workflow.prompts import PHASE_PROMPTS
from tests.workflow_templates import finalize_sample_design
from agenthicc.workflows.create_workflow.runner import (
    CACHE_CONTRACT,
    _PHASE_INDEX,
    _PHASE_NAMES,
    CreateWorkflowRunner,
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
from agenthicc.workflows.plugin import PhaseRole, PhaseSpec, WorkflowContext, WorkflowParams
from tests.workflow_templates import load_runner_module, write_template_package

pytestmark = pytest.mark.unit


# ── helpers ───────────────────────────────────────────────────────────────────

#: A declarative-only workflow: valid, but flagged for shipping no runner.
_GOOD_SOURCE = '''\
"""demo workflow."""

from __future__ import annotations

from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin


class Demo(WorkflowPlugin):
    name = "demo"
    description = "A demo workflow."
    mode_bindings = []
    phases = [
        PhaseSpec(name="one", next="two"),
        PhaseSpec(name="two", on_reject="one"),
    ]

'''

#: The recommended shape: the workflow ships its own state-machine runner.
_RUNNER_SOURCE = '''\
"""demo workflow with its own runner."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from collections.abc import Mapping

from agenthicc.workflows.base_runner import BaseWorkflowRunner
from agenthicc.workflows.plugin import PhaseSpec, WorkflowInvocation, WorkflowParams, WorkflowPlugin


@dataclass
class DemoContext:
    intent: str
    run_id: str
    shared_memory: object | None = None

    @property
    def state(self) -> DemoContext:
        return self

    @property
    def is_terminal(self) -> bool:
        return True


class DemoRunner(BaseWorkflowRunner):
    def __init__(self, config, mode_manager=None):
        self._cfg = config

    async def run(self, intent: str) -> DemoContext:
        handle = self._cfg.workflow_handle
        context = DemoContext(intent, handle.run_id, self._cfg.session_memory)
        handle.attach_context(context)
        event = asyncio.Event()
        handoff: dict[str, object] = {}
        transition = _make_transition(event, handoff)
        for attempt in range(2):
            await self.run_phase(
                intent=intent,
                tools=[transition],
                stable_system_prompt=CACHE_CONTRACT,
                system_prompt="You are in the review phase.",
            )
            if event.is_set():
                break
        if not event.is_set():
            raise RuntimeError("review phase did not commit its transition")
        handle.update_phase("one", 0, 2)
        handle.save_checkpoint(reason="phase_boundary:one")
        return context

    async def resume(self, context: object) -> object:
        return context


class Demo(WorkflowPlugin):
    name = "demo"
    description = "A demo workflow."
    invocation = WorkflowInvocation(when_to_use="Run the demo.", returns="A demo result.")
    mode_bindings = []
    phases = [
        PhaseSpec(name="one", next="two"),
        PhaseSpec(name="two", on_reject="one"),
    ]

    @classmethod
    def build_params(cls, source: Mapping[str, object]) -> WorkflowParams:
        if source:
            raise ValueError("This workflow takes no parameters.")
        return WorkflowParams()

    @classmethod
    def build_runner(cls, config, mode_manager):
        return DemoRunner(config, mode_manager)

    @classmethod
    def checkpoint_context_to_payload(cls, context):
        assert isinstance(context, DemoContext)
        return {"intent": context.intent, "run_id": context.run_id}

    @classmethod
    def checkpoint_context_from_payload(cls, payload, memory=None):
        return DemoContext(
            intent=str(payload["intent"]),
            run_id=str(payload["run_id"]),
            shared_memory=memory,
        )
'''

_STRICT_RUNNER_SOURCE = (
    _RUNNER_SOURCE
    + """

import asyncio
from lauren_ai._tools import tool as _tool
from agenthicc.tools.capabilities import tool_control
from agenthicc.workflows.phase_transition import record_phase_transition

CACHE_CONTRACT = "Ask clarifying questions for ambiguous requirements; do not guess. " \
    "Explain ask_user timed_out results, best-effort decisions, and assumptions. " \
    "Inherit workspace_access and preserve conversation_id."

async def _run_phase(self, intent: str) -> str:
    return await self.run_phase(
        intent=intent,
        stable_system_prompt=CACHE_CONTRACT,
        system_prompt=intent,
    )

def _make_transition(event: asyncio.Event, handoff: dict[str, object]):
    @tool_control
    @_tool()
    async def finalize(summary: str) -> dict[str, object]:
        return record_phase_transition(
            event, handoff, outcome="complete", summary=summary
        )
    return finalize

_LIFECYCLE_CONTRACT = (
    "PhaseAnnotation publish_phase_annotation update_phase checkpoint_phase_boundary "
    "save_checkpoint reconcile_phase_cursor plan_version phase_attempts completed_phases "
    "phase_history last_boundary PhaseBoundaryError raise phase_index total_phases "
    "attach_context"
)
"""
)


def _write(root: Path, name: str, source: str) -> Path:
    """Write *source* to ``<root>/workflows/<name>`` and return the path."""
    directory = root / "workflows"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(source, encoding="utf-8")
    return path


def _runner(*, max_attempts: int = 3, max_turns: int = 5) -> CreateWorkflowRunner:
    """Build a CreateWorkflowRunner over stubbed session singletons."""
    app = AppState.create()

    async def emit(_event: object) -> None:
        return None

    cfg = AgenthiccConfig()
    cfg.execution.model = "global"  # type: ignore[misc]
    cfg.execution.authoring_max_generation_attempts = max_attempts
    cfg.execution.authoring_max_phase_turns = max_turns
    cfg.execution.effective_usable_budget = lambda: 10_000  # type: ignore[method-assign]
    config = WorkflowConfig(
        conv_store=app.conversation,
        app_state=app,
        processor=SimpleNamespace(emit=emit),  # type: ignore[arg-type]
        agent_runner=SimpleNamespace(
            _transport=SimpleNamespace(_config=SimpleNamespace(model="transport"))
        ),  # type: ignore[arg-type]
        approval_svc=None,
        cfg=cfg,
        skills=SurfaceHolder(MappingProxyType({})),
        tool_surface=ToolSurfaceHolder(ToolSurface(0, ())),
        mcp_registry=None,
        mention_cache=SimpleNamespace(),  # type: ignore[arg-type]
        agents_registry=SimpleNamespace(),  # type: ignore[arg-type]
    )
    runner = CreateWorkflowRunner(config)
    runner._cfg.app_state.update_workflow_phase = MagicMock()  # type: ignore[method-assign]
    runner._cfg.conv_store.append_event = MagicMock()  # type: ignore[method-assign]
    return runner


def _ctx(intent: str = "make me a workflow") -> CreateWorkflowContext:
    return CreateWorkflowContext(intent=intent, run_id="run", shared_memory=MagicMock())


def _prepare_authoring_lease(root: Path, workflow_name: str = "demo") -> AuthoringLease:
    from agenthicc.workflows.create_workflow.authoring import (
        begin_authoring,
        inspect_existing_target,
        prepare_authoring,
    )

    snapshot = inspect_existing_target(root, run_id="run", workflow_name=workflow_name)
    lease = prepare_authoring(
        root,
        run_id="run",
        workflow_name=workflow_name,
        expected_original_fingerprint=snapshot.fingerprint,
    )
    begin_authoring(lease)
    return lease


def _authoring_context(root: Path, source: str = _STRICT_RUNNER_SOURCE) -> CreateWorkflowContext:
    from agenthicc.workflows.create_workflow.authoring import scan_package

    ctx = _ctx()
    ctx.design = "the design"
    ctx.phase_plan.add_phase("one", "Do the first part.")
    ctx.phase_plan.add_phase("two", "Do the second part.")
    ctx.phase_plan.set_transition("one", "done", "two")
    ctx.phase_plan.set_transition("two", "rejected", "one")  # the source's on_reject edge
    ctx.workflow_name = "demo"
    lease = _prepare_authoring_lease(root)
    ctx.authoring_lease = lease
    ctx.generated_path = lease.target_path
    package = Path(lease.target_path)
    package.mkdir(parents=True, exist_ok=True)
    (package / "runner.py").write_text(source, encoding="utf-8")
    ctx.package_manifest = scan_package(lease)
    return ctx


async def _write_generated_package(tools: object, source: str = _STRICT_RUNNER_SOURCE) -> None:
    result = await _call(tools, "write_file", "runner.py", source)
    assert isinstance(result, dict) and result["ok"] is True


async def _complete_generation(
    tools: object,
    summary: str = "wrote it",
    source: str = _STRICT_RUNNER_SOURCE,
) -> object:
    await _write_generated_package(tools, source)
    return await _call(tools, "mark_generation_complete", summary)


def _by_name(tools: object) -> dict[str, object]:
    """Index a phase's tool list by tool function name."""
    assert isinstance(tools, list)
    return {getattr(tool, "__name__", ""): tool for tool in tools}


async def _call(tools: object, name: str, *args: object) -> object:
    """Invoke the tool called *name* from a phase's tool list."""
    tool = _by_name(tools)[name]
    assert callable(tool)
    return await tool(*args)


# ── state ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("state", "terminal"),
    [
        (CreateWorkflowState.DESIGN, False),
        (CreateWorkflowState.GENERATE, False),
        (CreateWorkflowState.VALIDATE, False),
        (CreateWorkflowState.SUMMARIZE, False),
        (CreateWorkflowState.COMPLETE, True),
        (CreateWorkflowState.EXITED, True),
        (CreateWorkflowState.FAILED, True),
    ],
)
def test_state_terminality(state: CreateWorkflowState, terminal: bool) -> None:
    assert state.is_terminal is terminal


def test_state_members_cover_every_phase_and_outcome() -> None:
    names = {member.name for member in CreateWorkflowState}
    assert names == {
        "DESIGN",
        "GENERATE",
        "VALIDATE",
        "SUMMARIZE",
        "COMPLETE",
        "EXITED",
        "FAILED",
    }


def test_phase_artifact_defaults_are_independent() -> None:
    first = PhaseArtifact(phase="design", kind="design", content="a")
    second = PhaseArtifact(phase="generate", kind="workflow_file", content="b")
    first.metadata["x"] = 1
    assert second.metadata == {}
    assert isinstance(first.created_at, float)


def test_context_add_artifact_is_keyed_by_phase_and_latest_wins() -> None:
    ctx = _ctx()
    ctx.add_artifact(PhaseArtifact(phase="generate", kind="workflow_file", content="first"))
    ctx.add_artifact(PhaseArtifact(phase="generate", kind="workflow_file", content="second"))
    assert list(ctx.artifacts) == ["generate"]
    assert ctx.artifacts["generate"].content == "second"


def test_context_defaults_are_empty() -> None:
    ctx = CreateWorkflowContext(intent="i", run_id="r")
    assert ctx.design == ""
    assert ctx.workflow_name == ""
    assert ctx.generated_path == ""
    assert ctx.repair_budget.used == 0
    assert ctx.artifacts == {}
    assert ctx.command_outcomes == []
    assert ctx.shared_memory is None


@pytest.mark.asyncio
async def test_yolo_generation_override_restores_prior_mode_on_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _runner()
    manager = ModeManager(app_state=runner._cfg.app_state)
    runner._mode_manager = manager

    async def cancelled_turn(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", cancelled_turn)
    with pytest.raises(asyncio.CancelledError):
        await runner._run_turn(
            "generate",
            tools=[],
            mode="Yolo",
            system_prompt="write the workflow",
            max_turns=1,
            ctx=_ctx(),
        )

    assert manager.active_name == "Safe"
    assert runner._cfg.app_state.active_mode().name == "Safe"


# ── phase_tools: name validation ──────────────────────────────────────────────


@pytest.mark.parametrize("name", ["a", "demo", "my_workflow", "wf2", "a_1_b"])
def test_validate_workflow_name_accepts_slugs(name: str) -> None:
    assert validate_workflow_name(name) is None


@pytest.mark.parametrize(
    "name",
    ["", "  ", "Demo", "my-workflow", "2fast", "_leading", "with space", "trailing!"],
)
def test_validate_workflow_name_rejects_bad_slugs(name: str) -> None:
    assert validate_workflow_name(name) is not None


def test_validate_workflow_name_rejects_non_strings() -> None:
    assert validate_workflow_name(None) is not None
    assert validate_workflow_name(7) is not None


def test_transition_failure_shape() -> None:
    result = _transition_failure("Broke.", "Do this.", approved=False)
    assert result["ok"] is False
    assert result["error"] == "Broke."
    assert result["fix"] == "Do this."
    assert result["message"] == "Broke. Fix: Do this."
    assert result["approved"] is False


# ── phase_tools: design ───────────────────────────────────────────────────────


_PLAN_TOOLS = {
    "add_phase",
    "update_phase",
    "remove_phase",
    "set_transition",
    "remove_transition",
    "show_phase_plan",
}


async def test_design_tools_expose_exactly_the_plan_and_transition_surface() -> None:
    event, data = asyncio.Event(), {}
    tools = make_design_tools(event, data, PhasePlan(), exit_event=asyncio.Event())
    assert set(_by_name(tools)) == {*_PLAN_TOOLS, "finalize_design", "exit_create_workflow"}


async def test_design_tools_omit_exit_when_no_exit_event() -> None:
    tools = make_design_tools(asyncio.Event(), {}, PhasePlan())
    assert set(_by_name(tools)) == {*_PLAN_TOOLS, "finalize_design"}


async def test_finalize_design_sets_event_and_data() -> None:
    event, data = asyncio.Event(), {}
    plan = PhasePlan()
    tools = make_design_tools(event, data, plan)
    result = await finalize_sample_design(
        tools, phases=("one", "two"), workflow_name=" demo ", summary=" the design "
    )
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert event.is_set()
    assert data["workflow_name"] == "demo"
    assert isinstance(data["design"], str)
    assert data["design"].startswith("the design")
    assert "phases/one.py" in data["design"] and "one: done -> two" not in data["design"]
    assert plan.names == ("one", "two")


@pytest.mark.parametrize(
    ("summary", "name"),
    [("", "demo"), ("   ", "demo"), ("the design", ""), ("the design", "Bad-Name")],
)
async def test_finalize_design_validates_payload(summary: str, name: str) -> None:
    event, data = asyncio.Event(), {}
    plan = PhasePlan()
    tools = make_design_tools(event, data, plan)
    await _call(tools, "add_phase", "one", "Do it.")
    result = await _call(tools, "finalize_design", summary, name)
    assert isinstance(result, dict)
    assert result["ok"] is False
    assert not event.is_set()


async def test_finalize_design_is_refused_while_the_plan_has_a_defect() -> None:
    event, data = asyncio.Event(), {}
    tools = make_design_tools(event, data, PhasePlan())
    empty = await _call(tools, "finalize_design", "the design", "demo")
    assert isinstance(empty, dict) and empty["ok"] is False
    assert "no start phase" in str(empty["error"])
    await _call(tools, "add_phase", "one", "Do it.")
    await _call(tools, "add_phase", "two", "Check it.")
    unreachable = await _call(tools, "finalize_design", "the design", "demo")
    assert isinstance(unreachable, dict) and unreachable["ok"] is False
    assert "'two' is unreachable" in str(unreachable["error"])
    assert not event.is_set() and data == {}


async def test_exit_create_workflow_sets_exit_event_and_suggestion() -> None:
    event, data = asyncio.Event(), {}
    exit_event = asyncio.Event()
    tools = make_design_tools(event, data, PhasePlan(), exit_event=exit_event)
    result = await _call(tools, "exit_create_workflow", "  use /workflow code_plan  ")
    assert result == {"accepted": True}
    assert exit_event.is_set()
    assert data["suggestion"] == "use /workflow code_plan"
    assert not event.is_set()


# ── phase_tools: generation ───────────────────────────────────────────────────


async def test_mark_generation_complete_records_summary_and_package_manifest(
    tmp_path: Path,
) -> None:
    event, data = asyncio.Event(), {}
    lease = _prepare_authoring_lease(tmp_path)
    (Path(lease.target_path) / "runner.py").write_text(_RUNNER_SOURCE, encoding="utf-8")
    tools = make_generation_tools(event, data, lease)
    assert set(_by_name(tools)) == {"mark_generation_complete"}
    result = await _call(tools, "mark_generation_complete", " wrote it ")
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert event.is_set()
    assert data["summary"] == "wrote it"
    manifest = data["manifest"]
    assert isinstance(manifest, PackageManifest)
    assert manifest.workflow_name == "demo"
    assert manifest.target_path == lease.target_path


@pytest.mark.parametrize("summary", ["", "  ", "x" * 4001])
async def test_mark_generation_complete_validates_summary(summary: str, tmp_path: Path) -> None:
    event, data = asyncio.Event(), {}
    lease = _prepare_authoring_lease(tmp_path)
    (Path(lease.target_path) / "runner.py").write_text(_RUNNER_SOURCE, encoding="utf-8")
    tools = make_generation_tools(event, data, lease)
    result = await _call(tools, "mark_generation_complete", summary)
    assert isinstance(result, dict)
    assert result["ok"] is False
    assert not event.is_set()
    assert data == {}


async def test_mark_generation_complete_rejects_package_without_runner(tmp_path: Path) -> None:
    event, data = asyncio.Event(), {}
    lease = _prepare_authoring_lease(tmp_path)
    tools = make_generation_tools(event, data, lease)
    result = await _call(tools, "mark_generation_complete", "written")
    assert isinstance(result, dict)
    assert result["ok"] is False
    assert not event.is_set()
    assert data == {}


# ── phase_tools: validation ───────────────────────────────────────────────────


async def test_validation_tools_expose_approve_and_reject() -> None:
    tools = make_validation_tools(asyncio.Event(), {})
    assert set(_by_name(tools)) == {"approve_workflow", "reject_workflow"}


async def test_approve_workflow_records_action_and_summary() -> None:
    event, data = asyncio.Event(), {}
    tools = make_validation_tools(event, data)
    result = await _call(tools, "approve_workflow", " it loads ")
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert event.is_set()
    assert data == {"action": "approve", "summary": "it loads"}


async def test_reject_workflow_records_action_and_reason() -> None:
    event, data = asyncio.Event(), {}
    tools = make_validation_tools(event, data)
    result = await _call(tools, "reject_workflow", " dangling next edge ")
    assert isinstance(result, dict)
    assert result["ok"] is True
    assert event.is_set()
    assert data == {"action": "reject", "reason": "dangling next edge"}


@pytest.mark.parametrize("tool_name", ["approve_workflow", "reject_workflow"])
async def test_validation_tools_reject_empty_payload(tool_name: str) -> None:
    event, data = asyncio.Event(), {}
    tools = make_validation_tools(event, data)
    result = await _call(tools, tool_name, "   ")
    assert isinstance(result, dict)
    assert result["ok"] is False
    assert not event.is_set()
    assert data == {}


# ── inspection_tools ──────────────────────────────────────────────────────────


def test_inspection_tools_are_the_documented_set() -> None:
    tools = make_inspection_tools()
    assert [getattr(tool, "__name__", "") for tool in tools] == [
        "describe_phasespec",
        "list_tool_capabilities",
        "list_agent_roles",
        "describe_cloakbrowser_tools",
        "describe_playwright_tools",
        "describe_runner_pattern",
        "describe_phase_lifecycle",
        "show_phase_lifecycle_template",
        "describe_transition_tool_pattern",
        "show_example_workflow",
        "describe_prompt_cache_contract",
        "show_workflow_template",
        "describe_work_plan_helper",
    ]


async def test_phase_lifecycle_inspection_tools_expose_annotation_and_ordering() -> None:
    lifecycle = await _call(make_inspection_tools(), "describe_phase_lifecycle")
    template = await _call(make_inspection_tools(), "show_phase_lifecycle_template")
    assert isinstance(lifecycle, dict)
    assert isinstance(template, dict)
    assert lifecycle["schema_version"] == "agenthicc.phase-lifecycle.v1"
    assert "phase_index" in lifecycle["annotation_fields"]
    assert "total_phases" in lifecycle["annotation_fields"]
    assert "checkpoint_phase_boundary" in " ".join(lifecycle["boundary_order"])
    assert "PhaseAnnotation" in template["source"]
    assert "publish_phase_annotation" in template["source"]
    assert "checkpoint_phase_boundary" in template["source"]


async def test_describe_phasespec_covers_every_live_field() -> None:
    import dataclasses

    result = await _call(make_inspection_tools(), "describe_phasespec")
    assert isinstance(result, dict)
    fields = result["phasespec_fields"]
    assert isinstance(fields, list)
    described = {entry["name"] for entry in fields if isinstance(entry, dict)}
    assert described == {f.name for f in dataclasses.fields(PhaseSpec)}
    assert all(entry["purpose"] for entry in fields if isinstance(entry, dict))
    required = next(entry for entry in fields if entry["name"] == "name")  # type: ignore[index]
    assert required["default"] == "(required)"


async def test_list_tool_capabilities_covers_every_capability() -> None:
    result = await _call(make_inspection_tools(), "list_tool_capabilities")
    assert isinstance(result, dict)
    caps = result["capabilities"]
    assert isinstance(caps, list)
    listed = {entry["value"] for entry in caps if isinstance(entry, dict)}
    assert listed == {cap.value for cap in ToolCapability}
    assert all(entry["description"] for entry in caps if isinstance(entry, dict))


async def test_list_agent_roles_covers_every_phase_role() -> None:
    result = await _call(make_inspection_tools(), "list_agent_roles")
    assert isinstance(result, dict)
    expected = {
        value
        for name, value in vars(PhaseRole).items()
        if not name.startswith("_") and isinstance(value, str)
    }
    assert set(result["agent_types"]) == expected  # type: ignore[arg-type]


async def test_browser_inspection_matches_live_backend_contracts() -> None:
    from agenthicc.config import CloakBrowserSettings, PlaywrightSettings, ToolSettings
    from agenthicc.tools.cloakbrowser.agent_tools import CLOAKBROWSER_AGENT_TOOLS
    from agenthicc.tools.playwright.agent_tools import PLAYWRIGHT_AGENT_TOOLS

    tools = make_inspection_tools()
    cloak = await _call(tools, "describe_cloakbrowser_tools")
    playwright = await _call(tools, "describe_playwright_tools")
    assert isinstance(cloak, dict)
    assert isinstance(playwright, dict)

    cloak_settings = CloakBrowserSettings()
    playwright_settings = PlaywrightSettings()
    default_backend = ToolSettings().browser_backend
    assert cloak["tool_names"] == list(CLOAKBROWSER_AGENT_TOOLS)
    assert playwright["tool_names"] == list(PLAYWRIGHT_AGENT_TOOLS)
    assert cloak["enabled_by_default"] is cloak_settings.enabled
    assert playwright["enabled_by_default"] is playwright_settings.enabled
    assert cloak["selected_by_default"] is (default_backend == "cloakbrowser")
    assert playwright["selected_by_default"] is (default_backend == "playwright")
    assert cloak["dependency_optional"] is True
    assert playwright["dependency_optional"] is True
    assert "except *_status" in str(cloak["operation_id"])
    assert "except *_status" in str(playwright["operation_id"])
    assert any("loopback" in item for item in cloak["security"])  # type: ignore[union-attr]
    assert any("loopback" in item for item in playwright["security"])  # type: ignore[union-attr]


def test_package_check_is_execute_gated_and_takes_no_path(tmp_path: Path) -> None:
    import inspect

    lease = _prepare_authoring_lease(tmp_path)
    (validator,) = make_package_check_tools(lease, PhasePlan(), lambda: {})
    assert getattr(validator, "__name__", "") == "validate_workflow_cache_contract"
    assert get_tool_capabilities(validator) == {ToolCapability.READ, ToolCapability.EXECUTE}
    assert not inspect.signature(validator).parameters  # type: ignore[arg-type]


async def test_show_workflow_template_is_the_custom_runner_shape(
    tmp_path: Path,
) -> None:
    result = await _call(make_inspection_tools(), "show_workflow_template")
    assert isinstance(result, dict)
    assert result["style"] == "cache-stable-runner"
    assert result["path"] == ".agenthicc/workflows/release_check"
    assert result["entry_point"] == ".agenthicc/workflows/release_check/runner.py"
    files = result["files"]
    assert isinstance(files, dict)

    # The example is the shape the prompts demand, each element in the module
    # the layout contract gives it (PRD-271).
    expected: dict[str, tuple[str, ...]] = {
        "state.py": (
            "class ReleaseState(Enum)",
            "def is_terminal",
            "@dataclasses.dataclass",
            "class ReleaseContext",
            "def context_to_payload(",
            "def context_from_payload(",
        ),
        "contract.py": ("CACHE_CONTRACT = ", "ask_user"),
        "phases/plan.py": (
            "PROMPT = (",
            "def make_tools(",
            "async def run(runner: CodePlanRunner, ctx: ReleaseContext,",
            "asyncio.Event",
            "runner.run_phase(",
            "submit_release_plan(summary)",
            'record_phase_transition(event, data, outcome="planned", summary=summary)',
            "from agenthicc.workflows.phase_transition import record_phase_transition",
            "from agenthicc.tools.capabilities import tool_control",
            "@tool_control",
        ),
        "phases/verify.py": (
            "release_passed(summary)",
            "release_blocked(summary)",
            "verification is the work of this",
            "def gate(runner: CodePlanRunner, ctx: ReleaseContext) -> str:",
        ),
        "phases/report.py": ("PROMPT = (", "async def run("),
        "runner.py": (
            "class ReleaseCheckRunner(CodePlanRunner)",
            "while not state.is_terminal",
            "match state:",
            "async def resume(",
            "def build_runner(",
            "checkpoint_context_to_payload",
            "checkpoint_context_from_payload",
            "from .phases import plan, report, verify",
            "system_prompt_override=verify.PROMPT",
        ),
    }
    for relative, fragments in expected.items():
        for required in fragments:
            assert required in files[relative], f"{relative}: {required}"

    path = write_template_package(tmp_path / "workflows" / "release_check")
    report = validate_workflow_file(str(path), expected_name="release_check", root=tmp_path)
    assert report.ok, report.render()
    assert report.warnings == (), report.render()
    assert report.phase_names == ("plan", "verify", "report")

    strict_report = validate_workflow_file(
        str(path),
        expected_name="release_check",
        root=tmp_path,
    )
    assert strict_report.ok, strict_report.render()
    assert strict_report.cache_contract == "contract-native"

    module = load_runner_module(path)
    memory = object()
    context = module.ReleaseContext(
        intent="release it",
        run_id="generated-run",
        state=module.ReleaseState.VERIFY,
        phase_iteration=4,
        artifacts={"plan": "checks"},
        shared_memory=memory,
    )
    payload = module.ReleaseCheckWorkflow.checkpoint_context_to_payload(context)
    restored = module.ReleaseCheckWorkflow.checkpoint_context_from_payload(payload, memory)
    assert restored.state is module.ReleaseState.VERIFY
    assert restored.phase_iteration == 4
    assert restored.artifacts == {"plan": "checks"}
    assert restored.shared_memory is memory
    assert "shared_memory" not in payload


async def test_show_example_workflow_is_the_declarative_fallback(tmp_path: Path) -> None:
    import inspect

    tool = _by_name(make_inspection_tools())["show_example_workflow"]
    assert not inspect.signature(tool).parameters  # type: ignore[arg-type]
    result = await _call(make_inspection_tools(), "show_example_workflow")
    assert isinstance(result, dict)
    assert result["style"] == "declarative"
    assert result["path"] == ".agenthicc/workflows/doc_review"
    assert result["entry_point"] == ".agenthicc/workflows/doc_review/runner.py"
    assert "show_workflow_template()" in str(result["note"])
    source = result["source"]
    assert isinstance(source, str)
    assert "BaseWorkflowRunner" not in source
    assert "phase-transition tool is" in source

    path = tmp_path / "workflows" / "doc_review"
    path.mkdir(parents=True)
    (path / "runner.py").write_text(source, encoding="utf-8")
    report = validate_workflow_file(str(path), expected_name="doc_review", root=tmp_path)
    assert report.ok, report.render()
    # Valid, but flagged: two phases with no runner of its own.
    assert any("ships no runner" in warn for warn in report.warnings)


async def test_strict_validation_catches_factory_local_tool_control_mistakes(
    tmp_path: Path,
) -> None:
    path = write_template_package(
        tmp_path / "workflows" / "release_check",
        [
            (
                "from agenthicc.tools.capabilities import tool_control",
                "from lauren_ai._tools import tool_control",
            ),
            ("@tool_control\n", "@tool_control()\n"),
        ],
    )

    report = validate_workflow_file(
        str(path),
        expected_name="release_check",
        root=tmp_path,
    )
    assert report.ok
    assert any("bare decorator" in error for error in report.warnings)


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            "async def submit_release_plan(summary: str)",
            "async def submit_release_plan(plan: str)",
            "exactly one required provider-facing parameter",
        ),
        (
            "async def release_passed(summary: str)",
            "async def release_passed(summary: str, details: str)",
            "exactly one required provider-facing parameter",
        ),
        (
            "async def release_passed(summary: str)",
            "async def release_passed(summary: str, path: str)",
            "exactly one required provider-facing parameter",
        ),
        (
            "async def release_passed(summary: str)",
            "async def release_passed(summary: str, decision: bool)",
            "exactly one required provider-facing parameter",
        ),
        (
            "async def release_passed(summary: str)",
            "async def release_passed(summary: object)",
            "annotated str",
        ),
        (
            "from agenthicc.workflows.phase_transition import record_phase_transition",
            "from agenthicc.workflows.phase_transition import "
            "record_phase_transition as transition_recorder",
            "must delegate to the supported",
        ),
        (
            'return record_phase_transition(event, data, outcome="passed", summary=summary)',
            'if summary.startswith("PASS"):\n'
            '            return record_phase_transition(event, data, outcome="passed", summary=summary)\n'
            '            return {"ok": False}',
            "must only return one direct record_phase_transition",
        ),
    ],
)
async def test_strict_validation_enforces_summary_only_recording_transitions(
    tmp_path: Path,
    old: str,
    new: str,
    expected: str,
) -> None:
    path = write_template_package(tmp_path / "workflows" / "release_check", [(old, new)])

    report = validate_workflow_file(
        str(path),
        expected_name="release_check",
        root=tmp_path,
    )

    assert report.ok
    assert any(expected in error for error in report.warnings), report.render()


async def test_prompt_cache_inspection_describes_contract_and_template() -> None:
    tools = make_inspection_tools()
    contract = await _call(tools, "describe_prompt_cache_contract")
    assert isinstance(contract, dict)
    assert contract["contract_version"] == "agenthicc.prompt-cache.v1"
    assert any("CACHE_CONTRACT" in str(rule) for rule in contract["authoring_rules"])
    assert "ask_user" in contract["required_policy"]
    assert "history_compacted" in contract["invalidation_reasons"]
    ownership = contract["invalidation_reason_ownership"]
    assert ownership["tracked_by_workflow_handle"] == [
        "initial",
        "phase_context_changed",
        "stable_contract_changed",
        "connection_changed",
    ]
    assert "provider_expired" in ownership["not_tracked_by_workflow_handle"]
    assert "modal" in contract["provider_behavior"]

    template = await _call(tools, "show_workflow_template")
    assert isinstance(template, dict)
    assert template["style"] == "cache-stable-runner"
    assert "stable_system_prompt=CACHE_CONTRACT" in template["required_call"]
    assert "ask_user" in template["files"]["contract.py"]


def test_cache_validation_warns_about_a_dynamic_or_guessing_runner(tmp_path: Path) -> None:
    source = """
from agenthicc.workflows.code_plan.runner import CodePlanRunner
from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin

CACHE_CONTRACT = f"dynamic-{object()}"

class BadRunner(CodePlanRunner):
    async def run(self, intent):
        return None
    async def resume(self, context):
        return None

class BadWorkflow(WorkflowPlugin):
    name = "bad_cache"
    description = "bad"
    phases = [PhaseSpec(name="one")]
    @classmethod
    def build_runner(cls, config, mode_manager):
        return BadRunner(config, mode_manager)
"""
    path = tmp_path / "bad_cache.py"
    path.write_text(source, encoding="utf-8")
    report = validate_workflow_file(
        str(path),
        expected_name="bad_cache",
        root=tmp_path,
    )
    # The runner has no checkpoint codec, which is unloadable (PRD-276, PRD-279);
    # the cache findings are advice reported beside it.
    assert not report.ok
    assert any("checkpoint codec" in error for error in report.errors)
    assert report.cache_contract == "warning"
    assert any("immutable literal policy" in warning for warning in report.warnings)
    assert any("ask_user" in warning for warning in report.warnings)


def test_generated_runner_validation_rejects_resume_restart(tmp_path: Path) -> None:
    source = """
from agenthicc.workflows.code_plan.runner import CodePlanRunner
from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin

CACHE_CONTRACT = "stable ask_user clarifying ambiguous do not guess workspace_access"

class RestartRunner(CodePlanRunner):
    async def run(self, intent):
        return None
    async def resume(self, context):
        return await self.run(context.intent)

class RestartWorkflow(WorkflowPlugin):
    name = "restart_workflow"
    description = "restart test"
    phases = [PhaseSpec(name="one")]
    @classmethod
    def build_runner(cls, config, mode_manager):
        return RestartRunner(config, mode_manager)
    @classmethod
    def checkpoint_context_to_payload(cls, context):
        return {}
    @classmethod
    def checkpoint_context_from_payload(cls, payload, memory=None):
        return None
"""
    path = tmp_path / "restart_workflow.py"
    path.write_text(source, encoding="utf-8")
    report = validate_workflow_file(
        str(path),
        expected_name="restart_workflow",
        root=tmp_path,
    )
    assert report.ok
    assert any("silently restarts" in error for error in report.warnings)


def test_generated_runner_validation_rejects_swallowed_exceptions(tmp_path: Path) -> None:
    source = (
        _RUNNER_SOURCE
        + """

class SwallowRunner(BaseWorkflowRunner):
    async def run(self, intent):
        try:
            return intent
        except Exception:
            return None

    async def resume(self, context):
        return context
"""
    )
    path = tmp_path / "swallow_workflow.py"
    path.write_text(source, encoding="utf-8")
    report = validate_workflow_file(
        str(path),
        expected_name="demo",
        root=tmp_path,
    )
    assert report.ok
    assert any("silently returning" in error for error in report.warnings)


def test_generated_runner_validation_rejects_disabling_resumability(tmp_path: Path) -> None:
    source = (
        _RUNNER_SOURCE
        + """

    async def finalize_error(self, error):
        self._cfg.workflow_handle.finalize_failure(error, recoverable=False)
"""
    )
    path = tmp_path / "disable_resume_workflow.py"
    path.write_text(source, encoding="utf-8")
    report = validate_workflow_file(
        str(path),
        expected_name="demo",
        root=tmp_path,
    )
    assert report.ok
    assert any("recoverable=False" in error for error in report.warnings)


async def test_describe_runner_pattern_lists_every_required_element() -> None:
    result = await _call(make_inspection_tools(), "describe_runner_pattern")
    assert isinstance(result, dict)
    elements = " ".join(str(item) for item in result["required_elements"])  # type: ignore[union-attr]
    for required in (
        "State(Enum)",
        "dataclass",
        "is_terminal",
        "match state",
        "resume",
        "asyncio.Event",
        "@tool_control",
        "only a successful transition-tool call changes phase",
    ):
        assert required in elements, required
    assert result["when_required"]
    assert "run_phase(" in str(result["turn_api"])
    assert list(result["api_references"]) == [  # type: ignore[call-overload]
        "agenthicc.workflows.code_plan.runner:CodePlanRunner"
    ]


async def test_describe_transition_tool_pattern_returns_canonical_import_and_decorator() -> None:
    result = await _call(make_inspection_tools(), "describe_transition_tool_pattern")
    assert isinstance(result, dict)
    assert "from agenthicc.tools.capabilities import tool_control" in result["canonical_import"]
    assert (
        "from agenthicc.workflows.phase_transition import record_phase_transition"
        in result["canonical_import"]
    )
    assert (
        result["canonical_decorators"] == "@tool_control\n@tool()\nasync def transition(...): ..."
    )
    assert result["provider_schema"] == {
        "type": "object",
        "properties": {"summary": {"type": "string"}},
        "required": ["summary"],
        "additionalProperties": False,
    }
    assert result["summary_contract"]["maximum_characters"] == 4_000  # type: ignore[index]
    assert "not verified" in str(result["record_only_rule"])
    assert any("never write @tool_control()" in rule for rule in result["decorator_rules"])
    assert any("lauren_ai._tools" in rule for rule in result["decorator_rules"])


# ── validation: path handling ─────────────────────────────────────────────────


def test_validation_rejects_empty_path() -> None:
    report = validate_workflow_file("")
    assert not report.ok
    assert "mark_generation_complete" in report.errors[0]


def test_validation_refuses_paths_outside_the_workspace(tmp_path: Path) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text(_GOOD_SOURCE, encoding="utf-8")
    root = tmp_path / "project"
    root.mkdir()
    report = validate_workflow_file(str(outside), root=root)
    assert not report.ok
    assert "outside the workspace root" in report.errors[0]


def test_validation_reports_missing_file(tmp_path: Path) -> None:
    report = validate_workflow_file("workflows/nope.py", root=tmp_path)
    assert not report.ok
    assert "No file exists" in report.errors[0]


def test_validation_resolves_relative_paths_against_root(tmp_path: Path) -> None:
    _write(tmp_path, "demo.py", _GOOD_SOURCE)
    report = validate_workflow_file("workflows/demo.py", expected_name="demo", root=tmp_path)
    assert report.ok, report.render()
    assert report.path == str((tmp_path / "workflows" / "demo.py").resolve())


def test_validation_rejects_a_directory(tmp_path: Path) -> None:
    (tmp_path / "workflows").mkdir()
    report = validate_workflow_file("workflows", root=tmp_path)
    assert not report.ok
    assert "is a directory" in report.errors[0]


def test_validation_rejects_non_python_suffix(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.txt", _GOOD_SOURCE)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "does not end in .py" in report.errors[0]


def test_validation_rejects_underscore_prefixed_file(tmp_path: Path) -> None:
    path = _write(tmp_path, "_demo.py", _GOOD_SOURCE)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "starts with an underscore" in report.errors[0]


def test_validation_rejects_empty_file(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", "   \n")
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "is empty" in report.errors[0]


# ── validation: source handling ───────────────────────────────────────────────


def test_validation_reports_syntax_error_with_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", "def broken(:\n    pass\n")
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "syntax error on line 1" in report.errors[0]


def test_validation_reports_import_failure_with_exception_type(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", "raise ValueError('nope')\n")
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "ValueError: nope" in report.errors[0]


def test_validation_reports_sys_exit_as_import_failure(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", "import sys\nsys.exit(3)\n")
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "SystemExit" in report.errors[0]


def test_validation_requires_a_workflow_plugin_subclass(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", "class NotAPlugin:\n    pass\n")
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "no WorkflowPlugin subclass" in report.errors[0]


def test_validation_ignores_plugins_with_empty_names(tmp_path: Path) -> None:
    source = (
        "from agenthicc.workflows.plugin import WorkflowPlugin\n\n\n"
        "class Anonymous(WorkflowPlugin):\n    pass\n"
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert not report.ok
    assert "no WorkflowPlugin subclass" in report.errors[0]


def test_validation_accepts_a_correct_file(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", _RUNNER_SOURCE)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok
    assert report.errors == ()
    assert not [warn for warn in report.warnings if warn.startswith("layout:")]
    assert report.plugin_names == ("demo",)
    assert report.phase_names == ("one", "two")


def test_validation_rejects_a_custom_runner_without_checkpoint_codecs(tmp_path: Path) -> None:
    source = _RUNNER_SOURCE.split("    @classmethod\n    def checkpoint_context_to_payload", 1)[0]
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert not report.ok
    assert any("checkpoint codec" in error for error in report.errors)
    assert any("checkpoint_context_to_payload()" in error for error in report.errors)
    assert any("checkpoint_context_from_payload()" in error for error in report.errors)


def test_validation_rejects_a_custom_runner_with_only_one_codec(tmp_path: Path) -> None:
    source = _RUNNER_SOURCE.replace(
        "    @classmethod\n    def checkpoint_context_from_payload(cls, payload, memory=None):\n"
        "        return DemoContext(\n"
        '            intent=str(payload["intent"]),\n'
        '            run_id=str(payload["run_id"]),\n'
        "            shared_memory=memory,\n"
        "        )\n",
        "",
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert not report.ok
    assert any("checkpoint_context_from_payload()" in error for error in report.errors)


# ── validation: the workflow's own runner ─────────────────────────────────────


def test_validation_warns_when_a_multi_phase_workflow_ships_no_runner(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", _GOOD_SOURCE)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok, report.render()
    assert any("ships no runner" in warn for warn in report.warnings)
    assert any("2 phases" in warn for warn in report.warnings)


def test_validation_stays_quiet_for_a_single_phase_workflow(tmp_path: Path) -> None:
    source = _GOOD_SOURCE.replace(
        '        PhaseSpec(name="one", next="two"),\n        PhaseSpec(name="two", on_reject="one"),\n',
        '        PhaseSpec(name="one"),\n',
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok, report.render()
    assert not any("ships no runner" in warn for warn in report.warnings)


def test_validation_warns_when_build_runner_returns_a_foreign_runner(tmp_path: Path) -> None:
    source = _GOOD_SOURCE + (
        "\n    @classmethod\n"
        "    def build_runner(cls, config, mode_manager):\n"
        "        raise NotImplementedError\n"
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok, report.render()
    assert any("defines no BaseWorkflowRunner subclass" in warn for warn in report.warnings)


def test_validation_rejects_an_abstract_runner(tmp_path: Path) -> None:
    source = _RUNNER_SOURCE.replace(
        "    async def resume(self, context: object) -> object:\n        return context\n", ""
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok
    assert any("is abstract" in err and "resume" in err for err in report.warnings)


def test_validation_accepts_a_runner_that_extends_code_plan(tmp_path: Path) -> None:
    source = '''\
"""demo workflow reusing the code_plan turn helper."""

from __future__ import annotations

from agenthicc.workflows.code_plan.runner import CodePlanRunner
from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin


class DemoRunner(CodePlanRunner):
    workflow_name = "demo"
    total_phases = 1

    async def run(self, intent: str) -> str:
        await self.run_phase(intent=intent, text=intent, system_prompt="Do it.")
        return intent

    async def resume(self, context: object) -> str:
        return ""


class Demo(WorkflowPlugin):
    name = "demo"
    description = "A demo workflow."
    mode_bindings = []
    phases = [PhaseSpec(name="one", next="two"), PhaseSpec(name="two")]

    @classmethod
    def build_runner(cls, config, mode_manager):
        return DemoRunner(config, mode_manager)

    @classmethod
    def checkpoint_context_to_payload(cls, context):
        return {"intent": getattr(context, "intent", "")}

    @classmethod
    def checkpoint_context_from_payload(cls, payload, memory=None):
        return payload
'''
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok, report.render()
    assert report.errors == (), report.render()


# ── validation: plugin contract ───────────────────────────────────────────────


def test_validation_flags_name_mismatch_against_approved_design(tmp_path: Path) -> None:
    path = _write(tmp_path, "other.py", _GOOD_SOURCE)
    report = validate_workflow_file(str(path), expected_name="expected", root=tmp_path)
    assert not report.ok
    assert any("approved workflow name is 'expected'" in err for err in report.errors)


def test_validation_warns_when_filename_does_not_match_workflow(tmp_path: Path) -> None:
    path = _write(tmp_path, "elsewhere.py", _GOOD_SOURCE)
    report = validate_workflow_file(str(path), expected_name="demo", root=tmp_path)
    assert report.ok, report.render()
    assert any("conventional filename" in warn for warn in report.warnings)


@pytest.mark.parametrize("reserved", ["code_plan", "create_workflow"])
def test_validation_rejects_builtin_names(tmp_path: Path, reserved: str) -> None:
    path = _write(tmp_path, f"{reserved}.py", _GOOD_SOURCE.replace('"demo"', f'"{reserved}"'))
    report = validate_workflow_file(str(path), expected_name=reserved, root=tmp_path)
    assert report.ok
    assert any("builtin workflow" in err for err in report.warnings)


def test_validation_requires_a_description(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", _GOOD_SOURCE.replace('"A demo workflow."', '""'))
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("description is empty" in err for err in report.warnings)


def test_validation_requires_list_mode_bindings(tmp_path: Path) -> None:
    path = _write(
        tmp_path, "demo.py", _GOOD_SOURCE.replace("mode_bindings = []", 'mode_bindings = "Plan"')
    )
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("mode_bindings must be a list" in err for err in report.warnings)


def test_validation_reports_build_params_failure(tmp_path: Path) -> None:
    source = _GOOD_SOURCE + (
        "\n    @classmethod\n    def build_params(cls, source):\n        raise KeyError('model')\n"
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("build_params({}) raised KeyError" in err for err in report.warnings)


def test_validation_reports_build_params_wrong_return_type(tmp_path: Path) -> None:
    source = _GOOD_SOURCE + (
        "\n    @classmethod\n    def build_params(cls, source):\n        return {}\n"
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("not a WorkflowParams" in err for err in report.warnings)


# ── validation: phase graph ───────────────────────────────────────────────────


def test_validation_rejects_dangling_transition_edges(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", _GOOD_SOURCE.replace('next="two"', 'next="nowhere"'))
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("next='nowhere'" in err for err in report.warnings)


def test_validation_rejects_duplicate_phase_names(tmp_path: Path) -> None:
    path = _write(tmp_path, "demo.py", _GOOD_SOURCE.replace('name="two"', 'name="one"'))
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("repeats the phase name" in err for err in report.warnings)


def test_validation_rejects_non_phasespec_entries(tmp_path: Path) -> None:
    path = _write(
        tmp_path, "demo.py", _GOOD_SOURCE.replace('PhaseSpec(name="two", on_reject="one")', '"two"')
    )
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("not a PhaseSpec" in err for err in report.warnings)


def test_validation_rejects_non_positive_max_turns(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "demo.py",
        _GOOD_SOURCE.replace('name="one", next="two"', 'name="one", next="two", max_turns=0'),
    )
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("max_turns=0" in err for err in report.warnings)


def test_validation_rejects_non_list_phases(tmp_path: Path) -> None:
    source = _GOOD_SOURCE.split("    phases = [")[0] + '    phases = "one"\n'
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("must be a list of PhaseSpec" in err for err in report.warnings)


def test_validation_rejects_empty_phases_with_default_runner(tmp_path: Path) -> None:
    source = _GOOD_SOURCE.split("    phases = [")[0] + "    phases = []\n"
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok
    assert any("phases is empty" in err for err in report.warnings)


def test_validation_only_warns_about_empty_phases_with_a_custom_runner(tmp_path: Path) -> None:
    source = _GOOD_SOURCE.split("    phases = [")[0] + (
        "    phases = []\n\n"
        "    @classmethod\n"
        "    def build_runner(cls, config, mode_manager):\n"
        "        raise NotImplementedError\n"
    )
    path = _write(tmp_path, "demo.py", source)
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok, report.render()
    assert any("custom runner drives every phase" in warn for warn in report.warnings)


def test_validation_warns_about_unknown_output_schema(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "demo.py",
        _GOOD_SOURCE.replace(
            'name="one", next="two"', 'name="one", next="two", output_schema="wat"'
        ),
    )
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok, report.render()
    assert any("output_schema='wat'" in warn for warn in report.warnings)


def test_validation_warns_about_unknown_agent_type(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "demo.py",
        _GOOD_SOURCE.replace(
            'name="one", next="two"', 'name="one", next="two", agent_type="wizard"'
        ),
    )
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok, report.render()
    assert any("agent_type='wizard'" in warn for warn in report.warnings)


def test_validation_warns_about_unreachable_phases(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "demo.py",
        _GOOD_SOURCE.replace('PhaseSpec(name="one", next="two")', 'PhaseSpec(name="one")'),
    )
    report = validate_workflow_file(str(path), root=tmp_path)
    assert report.ok, report.render()
    assert any("unreachable" in warn for warn in report.warnings)


# ── validation: report rendering ──────────────────────────────────────────────


def test_report_render_pass_mentions_clean_import() -> None:
    text = ValidationReport(path="/x/demo.py", ok=True, phase_names=("a", "b")).render()
    assert "result: PASS" in text
    assert "a → b" in text
    assert "imports cleanly" in text


def test_report_render_fail_numbers_errors_and_warnings() -> None:
    text = ValidationReport(
        path="/x/demo.py",
        ok=False,
        errors=("first bad thing", "second bad thing"),
        warnings=("a nit",),
        plugin_names=("demo",),
    ).render()
    assert "result: FAIL" in text
    assert "unloadable (2)" in text
    assert "1. first bad thing" in text
    assert "2. second bad thing" in text
    assert "warnings (1)" in text
    assert "workflows found: demo" in text


def test_report_render_handles_unresolved_path() -> None:
    assert "(unresolved)" in ValidationReport(path="", ok=False).render()


# ── definition ────────────────────────────────────────────────────────────────


def test_plugin_identity_and_phase_order() -> None:
    assert CreateWorkflow.name == "create_workflow"
    assert CreateWorkflow.description
    assert CreateWorkflow.mode_bindings == []
    assert CreateWorkflow.phase_names() == list(_PHASE_NAMES)


def test_plugin_phase_graph_matches_the_runner_state_machine() -> None:
    phases = {phase.name: phase for phase in CreateWorkflow.phases}
    assert phases["design"].next == "generate"
    assert phases["design"].require_plan_finalization is True
    assert phases["generate"].next == "validate"
    assert phases["generate"].mode_override is None
    assert phases["generate"].require_explicit_completion is True
    assert phases["validate"].next == "summarize"
    assert phases["validate"].on_reject == "generate"
    assert phases["validate"].require_explicit_review is True
    assert phases["summarize"].next is None
    assert phases["summarize"].output_schema == "free_text"


def test_every_phase_has_a_prompt_and_positive_turn_budget() -> None:
    for phase in CreateWorkflow.phases:
        assert phase.system_prompt_override.strip(), phase.name
        assert phase.max_turns >= 1, phase.name


def test_plugin_phase_indexes_match_the_runner() -> None:
    assert _PHASE_INDEX == {name: i for i, name in enumerate(CreateWorkflow.phase_names())}
    assert len(CreateWorkflow.phases) == CreateWorkflowRunner.total_phases
    assert CreateWorkflowRunner.workflow_name == CreateWorkflow.name


def test_build_params_reads_strings_and_ignores_other_types() -> None:
    params = CreateWorkflow.build_params(
        {
            "design_model": "d",
            "generate_model": "g",
            "validate_model": 7,
            "summary_model": None,
            "unrelated": "x",
        }
    )
    assert isinstance(params, CreateWorkflowParams)
    assert params.get_phase_models() == {
        "design": "d",
        "generate": "g",
        "validate": "",
        "summarize": "",
    }


def test_build_params_defaults_to_empty_overrides() -> None:
    params = CreateWorkflow.build_params({})
    assert isinstance(params, WorkflowParams)
    assert set(params.get_phase_models().values()) == {""}


def test_build_runner_returns_the_state_machine_runner() -> None:
    runner = _runner()
    built = CreateWorkflow.build_runner(runner._cfg, None)
    assert isinstance(built, CreateWorkflowRunner)
    assert built.workflow_name == "create_workflow"
    assert built.total_phases == 4


# ── runner: helpers ───────────────────────────────────────────────────────────


def test_runner_reads_authoring_budgets_from_config() -> None:
    runner = _runner(max_attempts=7, max_turns=11)
    assert runner._max_attempts == 7
    assert runner._max_phase_turns == 11
    assert runner._initial_repair_budget.max_cycles == 3


def test_runner_clamps_non_positive_budgets() -> None:
    runner = _runner(max_attempts=0, max_turns=-5)
    assert runner._max_attempts == 1
    assert runner._max_phase_turns == 1


def test_phase_model_prefers_params_then_class_attribute() -> None:
    runner = _runner()
    assert runner._phase_model("generate") == ""

    runner.generate_model = "class-attr"
    assert runner._phase_model("generate") == "class-attr"

    runner._cfg = __import__("dataclasses").replace(
        runner._cfg, params=CreateWorkflowParams(generate_model="from-toml")
    )
    assert runner._phase_model("generate") == "from-toml"


def test_phase_model_maps_summarize_onto_summary_model() -> None:
    runner = _runner()
    runner.summary_model = "cheap"
    assert runner._phase_model("summarize") == "cheap"
    assert runner._phase_model("unknown-phase") == ""


def test_target_path_uses_the_project_workflow_directory() -> None:
    runner = _runner()
    assert runner._target_path("demo") == ".agenthicc/workflows/demo"
    assert runner._target_path("") == ".agenthicc/workflows/my_workflow"


def test_workspace_root_is_the_current_directory() -> None:
    assert _runner()._workspace_root() == Path.cwd()


@pytest.mark.parametrize(
    ("state", "status"),
    [
        (CreateWorkflowState.COMPLETE, "complete"),
        (CreateWorkflowState.EXITED, "exited"),
        (CreateWorkflowState.FAILED, "failed"),
    ],
)
def test_final_status_mapping(state: CreateWorkflowState, status: str) -> None:
    assert CreateWorkflowRunner._final_status(state) == status


def test_route_repair_counts_cycles_then_fails() -> None:
    runner = _runner()
    ctx = _ctx()
    ctx.repair_budget = RepairBudget(max_cycles=2)
    assert runner._route_repair(ctx, " fix the edge ") is CreateWorkflowState.GENERATE
    assert ctx.repair_budget.used == 1
    assert ctx.rejection_reason == "fix the edge"
    assert runner._route_repair(ctx, "again") is CreateWorkflowState.GENERATE
    assert runner._route_repair(ctx, "and again") is CreateWorkflowState.FAILED
    assert "limit 2" in ctx.fail_reason


async def test_dispatch_returns_terminal_states_unchanged() -> None:
    runner = _runner()
    ctx = _ctx()
    for state in (
        CreateWorkflowState.COMPLETE,
        CreateWorkflowState.EXITED,
        CreateWorkflowState.FAILED,
    ):
        assert await runner._dispatch(state, ctx) is state


def test_set_phase_forwards_everything_to_app_state() -> None:
    runner = _runner()
    ctx = _ctx()
    runner._set_phase("validate", 2, ctx)
    update = runner._cfg.app_state.update_workflow_phase
    assert isinstance(update, MagicMock)
    update.assert_called_once_with(
        workflow_name="create_workflow",
        phase_name="validate",
        phase_index=2,
        total_phases=4,
        run_id="run",
        intent=ctx.intent,
        model_id="transport",
    )


def test_base_tools_drops_blocked_capabilities_and_adds_memory_tools() -> None:
    import dataclasses

    from lauren_ai._tools import tool as _tool

    from agenthicc.tools.capabilities import tool_read, tool_write
    from agenthicc.tui.runtime.mode_manager import RuntimeMode

    @tool_write
    @_tool()
    async def writer(path: str) -> str:
        """A write-capable tool."""
        return path

    @tool_read
    @_tool()
    async def reader(path: str) -> str:
        """A read-only tool."""
        return path

    runner = _runner()
    runner._cfg = dataclasses.replace(
        runner._cfg, tool_surface=ToolSurfaceHolder(ToolSurface(0, tuple([writer, reader])))
    )
    runner._cfg.app_state.active_mode.set(
        RuntimeMode(name="Locked", blocked_capabilities=frozenset({ToolCapability.WRITE}))
    )

    names = {getattr(tool, "__name__", "") for tool in runner._base_tools()}
    assert "reader" in names
    assert "writer" not in names
    assert any("memory" in name for name in names)


def test_base_tools_keeps_everything_when_nothing_is_blocked() -> None:
    import dataclasses

    from lauren_ai._tools import tool as _tool

    from agenthicc.tools.capabilities import tool_write

    @tool_write
    @_tool()
    async def writer(path: str) -> str:
        """A write-capable tool."""
        return path

    runner = _runner()
    runner._cfg = dataclasses.replace(
        runner._cfg, tool_surface=ToolSurfaceHolder(ToolSurface(0, tuple([writer])))
    )
    names = {getattr(tool, "__name__", "") for tool in runner._base_tools()}
    assert "writer" in names


def test_base_tools_survives_a_broken_mcp_registry() -> None:
    import dataclasses

    class Broken:
        def all_tools(self) -> list[object]:
            raise RuntimeError("mcp server is down")

    runner = _runner()
    runner._cfg = dataclasses.replace(runner._cfg, mcp_registry=Broken())  # type: ignore[arg-type]
    assert runner._base_tools()  # memory tools still returned


# ── runner: design phase ──────────────────────────────────────────────────────


async def _design_turn(_text: str, **kwargs: object) -> None:
    await finalize_sample_design(kwargs["tools"])


async def test_design_transitions_to_generate_and_records_the_artifact() -> None:
    runner = _runner()
    ctx = _ctx()
    runner._run_turn = _design_turn  # type: ignore[method-assign]

    assert await runner._design(ctx) is CreateWorkflowState.GENERATE
    assert ctx.design.startswith("the design")
    assert ctx.phase_plan.names == ("one", "two")
    assert "phases/two.py" in ctx.design
    assert ctx.workflow_name == "demo"
    artifact = ctx.artifacts["design"]
    assert artifact.kind == "design"
    assert artifact.content == ctx.design
    assert artifact.metadata["workflow_name"] == "demo"


async def test_design_exits_when_the_agent_calls_exit() -> None:
    runner = _runner()
    ctx = _ctx()

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "exit_create_workflow", "just ask a question")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._design(ctx) is CreateWorkflowState.EXITED
    assert ctx.suggestion == "just ask a question"
    assert ctx.artifacts["design"].kind == "exit"


async def test_design_retries_then_fails_without_a_tool_call() -> None:
    runner = _runner(max_attempts=3)
    ctx = _ctx()
    seen: list[str] = []

    async def turn(text: str, **_kwargs: object) -> None:
        seen.append(text)

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._design(ctx) is CreateWorkflowState.FAILED
    assert len(seen) == 3
    assert seen[0] == ctx.intent
    assert seen[1] == seen[2] != ctx.intent
    assert "exhausted 3 attempts" in ctx.fail_reason
    assert "design" not in ctx.artifacts


async def test_design_finalization_on_a_later_attempt_still_advances() -> None:
    runner = _runner(max_attempts=3)
    ctx = _ctx()
    attempts = {"n": 0}

    async def turn(_text: str, **kwargs: object) -> None:
        attempts["n"] += 1
        if attempts["n"] < 2:
            return
        await _design_turn(_text, **kwargs)

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._design(ctx) is CreateWorkflowState.GENERATE
    assert ctx.artifacts["design"].metadata["attempts"] == 2


async def test_design_fails_fast_on_a_permanent_turn_error() -> None:
    runner = _runner(max_attempts=5)
    ctx = _ctx()
    calls = {"n": 0}

    async def turn(_text: str, **_kwargs: object) -> None:
        calls["n"] += 1
        raise RuntimeError("transport is gone")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._design(ctx) is CreateWorkflowState.FAILED
    assert calls["n"] == 1
    assert ctx.fail_reason == "RuntimeError: transport is gone"


async def test_design_propagates_cancellation() -> None:
    runner = _runner()

    async def turn(_text: str, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    runner._run_turn = turn  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await runner._design(_ctx())


async def test_design_injects_the_reference_and_transition_tools() -> None:
    runner = _runner()
    captured: list[str] = []

    async def turn(_text: str, **kwargs: object) -> None:
        captured.extend(_by_name(kwargs["tools"]))
        await _design_turn(_text, **kwargs)

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._design(_ctx())
    assert {
        "describe_phasespec",
        "list_tool_capabilities",
        "list_agent_roles",
        "describe_cloakbrowser_tools",
        "describe_playwright_tools",
        "describe_runner_pattern",
        "describe_transition_tool_pattern",
        "show_example_workflow",
        "describe_prompt_cache_contract",
        "show_workflow_template",
        "list_agenthicc_docs",
        "read_agenthicc_doc",
        "search_agenthicc_docs",
        "inspect_agenthicc_source",
        "search_agenthicc_source",
        "describe_authoring_session",
        "explain_authoring_tool_access",
        "finalize_design",
        "exit_create_workflow",
    } <= set(captured)
    # No file exists in the design phase, so nothing there can be validated.
    assert "validate_workflow_cache_contract" not in captured


@pytest.mark.asyncio
async def test_run_turn_appends_the_design_transition_instruction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _runner()
    event = asyncio.Event()
    data: dict[str, object] = {}
    tools = make_design_tools(event, data, PhasePlan(), asyncio.Event())
    captured: dict[str, object] = {}

    async def fake_turn(_text: str, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", fake_turn)
    context = _ctx()
    await runner._run_turn(
        "design a workflow",
        tools=tools,
        mode=None,
        system_prompt="Design the workflow.",
        max_turns=2,
        ctx=context,
        phase_name="design",
    )

    suffix = captured["system_prompt_suffix"]
    assert isinstance(suffix, str)
    assert "[PHASE TRANSITION TOOLS]" in suffix
    assert "`finalize_design`" in suffix
    assert "`exit_create_workflow`" in suffix
    assert "only after a transition tool call succeeds" in suffix

    prompt_contract = captured["prompt_contract"]
    assert CACHE_CONTRACT in prompt_contract.stable_system_prefix
    assert context.cache_diagnostic["contract_version"] == "agenthicc.prompt-cache.v1"
    assert context.cache_diagnostic["regions"] == [
        "stable_system_prefix",
        "dynamic_context",
        "stable_tools",
        "phase_tools",
    ]
    assert "Design the workflow." not in repr(context.cache_diagnostic)


async def test_design_prompt_requires_the_workflow_to_ship_its_own_runner() -> None:
    runner = _runner()
    prompts: list[str] = []

    async def turn(_text: str, **kwargs: object) -> None:
        prompt = kwargs["system_prompt"]
        assert isinstance(prompt, str)
        prompts.append(prompt)
        await _design_turn(_text, **kwargs)

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._design(_ctx())
    prompt = prompts[0]
    assert "state enum" in prompt
    assert "context dataclass" in prompt
    assert "describe_runner_pattern()" in prompt
    assert "while not state.is_terminal" in prompt
    assert "match state" in prompt
    assert "resume(context)" in prompt
    assert "run_phase(" in prompt
    assert "build_runner()" in prompt
    assert "checkpoint payload fields" in prompt
    assert "memory reattachment" in prompt
    assert "exact transition tool(s)" in prompt
    assert "prose such as 'done' never advances" in prompt


async def test_generate_prompt_requires_writing_the_runner_not_a_stub(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"
    prompts: list[str] = []

    async def turn(_text: str, **kwargs: object) -> None:
        prompt = kwargs["system_prompt"]
        assert isinstance(prompt, str)
        prompts.append(prompt)
        await _complete_generation(kwargs["tools"])

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._generate(ctx)
    prompt = prompts[0]
    assert "runner.py" in prompt
    assert "canonical package directory already exists" in prompt
    assert "state enum" in prompt
    assert "build_runner()" in prompt
    assert "checkpoint_context_to_payload" in prompt
    assert "checkpoint_context_from_payload" in prompt
    assert "session_memory" in prompt
    assert "stub" in prompt
    assert "show_workflow_template()" in prompt
    assert "@tool_control" in prompt
    assert "only a successful transition-tool call changes phase" in prompt


async def test_generate_prompt_tells_the_agent_to_write_one_module_at_a_time(
    tmp_path: Path,
) -> None:
    """A whole workflow in one tool call can exceed the response limit and vanish."""
    runner = _validating_runner(tmp_path)
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"
    prompts: list[str] = []

    async def turn(_text: str, **kwargs: object) -> None:
        prompt = kwargs["system_prompt"]
        assert isinstance(prompt, str)
        prompts.append(prompt)
        await _complete_generation(kwargs["tools"])

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._generate(ctx)
    prompt = prompts[0]
    assert "WRITE THE PACKAGE ONE MODULE AT A TIME" in prompt
    assert "write_file(path, content)" in prompt
    assert "write runner.py last" in prompt
    assert "read_file(path)" in prompt
    assert "response limit" in prompt
    assert "an interrupted generation leaves whole modules on disk" in prompt
    assert "append_file(runner.py, content)" not in prompt


async def test_generate_reminder_tells_the_agent_to_resume_not_restart(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path, max_attempts=2)
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"
    texts: list[str] = []

    async def turn(text: str, **_kwargs: object) -> None:
        texts.append(text)

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._generate(ctx)
    reminder = texts[1]
    assert "response was too long and was discarded" in reminder
    assert "write the next missing one" in reminder
    assert "do not write again the modules that are already complete" in reminder


def test_definition_phase_prompts_are_the_prompts_the_runner_sends() -> None:
    assert tuple(PHASE_PROMPTS) == _PHASE_NAMES
    for phase in CreateWorkflow.phases:
        assert phase.system_prompt_override is PHASE_PROMPTS[phase.name], phase.name


async def test_design_prompt_carries_the_intent_and_authoring_guide() -> None:
    runner = _runner()
    prompts: list[str] = []

    async def turn(_text: str, **kwargs: object) -> None:
        prompt = kwargs["system_prompt"]
        assert isinstance(prompt, str)
        prompts.append(prompt)
        await _design_turn(_text, **kwargs)

    runner._run_turn = turn  # type: ignore[method-assign]
    ctx = _ctx("build me a doc review workflow")
    await runner._design(ctx)
    assert "build me a doc review workflow" in prompts[0]
    assert ".agenthicc/workflows/<name>/" in prompts[0]
    assert "describe_phasespec()" in prompts[0]
    assert "describe_prompt_cache_contract()" in prompts[0]
    assert "show_workflow_template()" in prompts[0]
    assert "validate_workflow_cache_contract" not in prompts[0]


# ── runner: generate phase ────────────────────────────────────────────────────


def _generated_ctx(path: str = ".agenthicc/workflows/demo") -> CreateWorkflowContext:
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"
    ctx.generated_path = path
    return ctx


async def test_generate_transitions_to_validate_and_records_the_artifact(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"

    async def turn(_text: str, **kwargs: object) -> None:
        await _complete_generation(kwargs["tools"])

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._generate(ctx) is CreateWorkflowState.VALIDATE
    assert ctx.generated_path == str(tmp_path / ".agenthicc" / "workflows" / "demo")
    assert ctx.generation_summary == "wrote it"
    assert ctx.package_manifest is not None
    artifact = ctx.artifacts["generate"]
    assert artifact.kind == "workflow_file"
    assert artifact.metadata["path"] == ".agenthicc/workflows/demo"


async def test_generate_injects_the_current_inspection_surface(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"
    captured: set[str] = set()

    async def turn(_text: str, **kwargs: object) -> None:
        captured.update(_by_name(kwargs["tools"]))
        await _complete_generation(kwargs["tools"])

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._generate(ctx) is CreateWorkflowState.VALIDATE
    assert {
        "describe_phasespec",
        "describe_prompt_cache_contract",
        "show_example_workflow",
        "show_workflow_template",
        "inspect_agenthicc_source",
        "validate_workflow_cache_contract",
    } <= captured


async def test_generate_runs_in_yolo_mode_with_the_design_in_the_prompt(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _ctx()
    ctx.design = "phases: draft then review"
    ctx.workflow_name = "demo"
    seen: dict[str, object] = {}

    async def turn(text: str, **kwargs: object) -> None:
        seen.update(kwargs)
        seen["text"] = text
        await _complete_generation(kwargs["tools"])

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._generate(ctx)
    assert seen["mode"] is None
    prompt = seen["system_prompt"]
    assert isinstance(prompt, str)
    assert "phases: draft then review" in prompt
    assert ".agenthicc/workflows/demo" in prompt
    assert ".agenthicc/workflows/demo" in str(seen["text"])


async def test_generate_keeps_package_writes_scoped_under_its_declared_mode(
    tmp_path: Path,
) -> None:
    """Generation only exposes scoped writers and preserves the active mode."""
    import dataclasses

    from lauren_ai._tools import tool as _tool

    from agenthicc.tools.capabilities import tool_write

    @tool_write
    @_tool()
    async def writer(path: str) -> str:
        """A write-capable tool."""
        return path

    runner = _validating_runner(tmp_path)
    runner._cfg = dataclasses.replace(
        runner._cfg, tool_surface=ToolSurfaceHolder(ToolSurface(0, tuple([writer])))
    )
    manager = ModeManager(app_state=runner._cfg.app_state, default_name="Safe")
    runner._mode_manager = manager
    published: list[str] = []
    manager.set_change_callback(lambda mode: published.append(mode.name))
    ctx = _ctx()
    ctx.design = "the design"
    ctx.workflow_name = "demo"
    seen: dict[str, object] = {}

    async def turn(_text: str, **kwargs: object) -> None:
        tools = _by_name(kwargs["tools"])
        seen["mode"] = kwargs["mode"]
        seen["names"] = set(tools)
        describe = tools["describe_authoring_session"]
        seen["session"] = await describe()  # type: ignore[operator]
        await _complete_generation(kwargs["tools"])

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._generate(ctx) is CreateWorkflowState.VALIDATE

    generate_spec = next(spec for spec in CreateWorkflow.phases if spec.name == "generate")
    assert seen["mode"] is generate_spec.mode_override is None
    names = seen["names"]
    assert isinstance(names, set)
    assert {"writer", "ask_user"}.isdisjoint(names)
    assert {
        "make_directory",
        "list_files",
        "read_file",
        "write_file",
        "append_file",
        "replace_in_file",
        "delete_file",
        "validate_workflow_cache_contract",
    } <= names
    session = seen["session"]
    assert isinstance(session, dict) and session["active_mode"] == "Safe"
    assert published == []
    assert manager.active_name == "Safe"


def test_every_phase_runs_under_the_mode_its_phasespec_declares() -> None:
    for spec in CreateWorkflow.phases:
        assert CreateWorkflowRunner._declared_mode(spec.name) == spec.mode_override
    with pytest.raises(KeyError):
        CreateWorkflowRunner._declared_mode("no_such_phase")


async def test_generate_repair_retains_the_rejected_package_and_feedback(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    rejected_source = (
        _STRICT_RUNNER_SOURCE + "\n# rejected candidate remains available for repair\n"
    )
    ctx = _authoring_context(tmp_path, rejected_source)
    ctx.rejection_reason = "dangling next edge"
    ctx.validation_report = "[DETERMINISTIC VALIDATION REPORT]\nresult: FAIL"
    rejected_manifest = ctx.package_manifest
    seen: dict[str, object] = {}

    async def turn(text: str, **kwargs: object) -> None:
        seen.update(kwargs)
        seen["text"] = text
        package = Path(ctx.authoring_lease.target_path) if ctx.authoring_lease else None
        assert package is not None
        assert (package / "runner.py").read_text(encoding="utf-8") == rejected_source
        result = await _call(kwargs["tools"], "read_file", "runner.py")
        assert isinstance(result, dict) and result["content"] == rejected_source
        await _complete_generation(kwargs["tools"], "fixed it")

    runner._run_turn = turn  # type: ignore[method-assign]
    await runner._generate(ctx)
    prompt = seen["system_prompt"]
    assert isinstance(prompt, str)
    assert "dangling next edge" in prompt
    assert "result: FAIL" in prompt
    assert rejected_manifest is not None
    assert rejected_manifest.render() in prompt
    assert "dangling next edge" in str(seen["text"])


async def test_generate_retries_then_fails_without_completion(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path, max_attempts=2)
    ctx = _ctx()
    ctx.workflow_name = "demo"
    seen: list[str] = []

    async def turn(text: str, **_kwargs: object) -> None:
        seen.append(text)

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._generate(ctx) is CreateWorkflowState.FAILED
    assert len(seen) == 2
    assert "exhausted 2 attempts" in ctx.fail_reason
    assert "generate" not in ctx.artifacts


async def test_generate_fails_fast_on_a_permanent_turn_error(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _ctx()
    ctx.workflow_name = "demo"

    async def turn(_text: str, **_kwargs: object) -> None:
        raise OSError("disk full")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._generate(ctx) is CreateWorkflowState.FAILED
    assert ctx.fail_reason == "OSError: disk full"


# ── runner: validate phase ────────────────────────────────────────────────────


def _validating_runner(tmp_path: Path, *, max_attempts: int = 3) -> CreateWorkflowRunner:
    runner = _runner(max_attempts=max_attempts)
    runner._workspace_root = lambda: tmp_path  # type: ignore[method-assign]
    return runner


async def test_validate_approves_a_loadable_workflow(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "approve_workflow", "imports and matches the design")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.SUMMARIZE, ctx.validation_report
    assert ctx.validation_summary == "imports and matches the design"
    assert ctx.rejection_reason == ""
    artifact = ctx.artifacts["validate"]
    assert artifact.kind == "validation_report"
    assert artifact.metadata["ok"] is True
    assert artifact.metadata["phase_names"] == ["one", "two"]


async def test_validate_rejection_routes_back_to_generate(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "reject_workflow", "the review phase prompt is wrong")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.GENERATE
    assert ctx.rejection_reason == "the review phase prompt is wrong"
    assert ctx.repair_budget.used == 1


async def test_validate_overrides_an_approval_that_contradicts_the_report(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path, "class Nope:\n    pass\n")

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "approve_workflow", "looks great to me")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.GENERATE
    assert ctx.validation_summary == ""
    assert "overridden" in ctx.rejection_reason
    assert "no WorkflowPlugin subclass" in ctx.rejection_reason
    assert ctx.artifacts["validate"].metadata["ok"] is False


async def test_validate_rejection_appends_deterministic_errors(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path, "class Nope:\n    pass\n")

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "reject_workflow", "it does not import")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.GENERATE
    assert ctx.rejection_reason.startswith("it does not import")
    assert "no WorkflowPlugin subclass" in ctx.rejection_reason


async def test_validate_fails_when_the_repair_budget_is_exhausted(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path, max_attempts=1)
    ctx = _authoring_context(tmp_path)
    ctx.repair_budget = RepairBudget(max_cycles=1, used=1)

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "reject_workflow", "still wrong")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.FAILED
    assert "limit 1" in ctx.fail_reason


async def test_validate_retries_then_fails_without_a_verdict(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path, max_attempts=2)
    ctx = _authoring_context(tmp_path)
    seen: list[str] = []

    async def turn(text: str, **_kwargs: object) -> None:
        seen.append(text)

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.FAILED
    assert len(seen) == 2
    assert "exhausted 2 attempts" in ctx.fail_reason


async def test_validate_fails_when_package_changes_after_generation(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)
    assert ctx.authoring_lease is not None
    (Path(ctx.authoring_lease.target_path) / "runner.py").unlink()

    async def turn(_text: str, **_kwargs: object) -> None:
        raise AssertionError("validation must reject package changes before the agent turn")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.FAILED
    assert "Canonical package ownership check failed" in ctx.fail_reason


async def test_validate_fails_fast_on_a_permanent_turn_error(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)

    async def turn(_text: str, **_kwargs: object) -> None:
        raise RuntimeError("model refused")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.FAILED
    assert ctx.fail_reason == "RuntimeError: model refused"


# ── runner: summarize phase ───────────────────────────────────────────────────


async def test_summarize_completes_and_records_the_artifact() -> None:
    runner = _runner()
    ctx = _generated_ctx()
    ctx.generation_summary = "wrote demo.py"
    ctx.validation_summary = "imports cleanly"
    seen: dict[str, object] = {}

    async def turn(text: str, **kwargs: object) -> None:
        seen["text"] = text
        seen.update(kwargs)

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._summarize(ctx) is CreateWorkflowState.COMPLETE
    assert "demo" in str(seen["text"])
    assert "imports cleanly" in str(seen["text"])
    artifact = ctx.artifacts["summarize"]
    assert artifact.kind == "summary"
    assert artifact.content == "imports cleanly"


async def test_summarize_turn_error_returns_failure_for_resume_finalizer() -> None:
    runner = _runner()
    ctx = _generated_ctx()

    async def turn(_text: str, **_kwargs: object) -> None:
        raise RuntimeError("summary model down")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._summarize(ctx) is CreateWorkflowState.FAILED
    assert "summary model down" in ctx.fail_reason
    assert "summarize" not in ctx.artifacts


async def test_summarize_propagates_cancellation() -> None:
    runner = _runner()

    async def turn(_text: str, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    runner._run_turn = turn  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await runner._summarize(_generated_ctx())


# ── runner: outer loop ────────────────────────────────────────────────────────


async def _happy_turn(_text: str, **kwargs: object) -> None:
    """Drive whichever phase's transition tool is present in *tools*."""
    tools = _by_name(kwargs["tools"])
    if "finalize_design" in tools:
        await finalize_sample_design(kwargs["tools"])
    elif "mark_generation_complete" in tools:
        await _complete_generation(kwargs["tools"])
    elif "approve_workflow" in tools:
        await _call(kwargs["tools"], "approve_workflow", "it loads")


async def test_run_walks_every_phase_and_completes(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    runner._run_turn = _happy_turn  # type: ignore[method-assign]

    ctx = await runner.run("author a demo workflow")

    assert isinstance(ctx, CreateWorkflowContext)
    assert ctx.workflow_name == "demo"
    assert ctx.design.startswith("the design")
    assert ctx.generation_summary == "wrote it"
    assert ctx.validation_summary == "it loads"
    assert ctx.fail_reason == ""
    assert set(ctx.artifacts) == {"design", "generate", "validate", "summarize"}
    assert runner._cfg.app_state.workflow_run().status == "complete"
    assert runner._cfg.app_state.workflow_run().current_phase is None


async def test_run_emits_the_expected_event_sequence(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    runner._run_turn = _happy_turn  # type: ignore[method-assign]

    emitted: list[tuple[str, dict[str, object]]] = []

    async def emit(event: object) -> None:
        emitted.append((event.event_type, dict(event.payload)))  # type: ignore[attr-defined]

    runner._cfg = __import__("dataclasses").replace(
        runner._cfg, processor=SimpleNamespace(emit=emit)
    )

    await runner.run("author a demo workflow")

    types = [name for name, _payload in emitted]
    assert types[0] == "WorkflowRunStarted"
    assert types[-1] == "WorkflowRunCompleted"
    started = [p for n, p in emitted if n == "WorkflowPhaseStarted"]
    assert [p["phase_name"] for p in started] == list(_PHASE_NAMES)
    completed = [p for n, p in emitted if n == "WorkflowPhaseCompleted"]
    assert [p["edge_label"] for p in completed] == ["generate", "validate", "summarize", None]
    assert emitted[0][1]["phase_names"] == list(_PHASE_NAMES)
    assert emitted[-1][1]["status"] == "complete"


async def test_run_records_the_exited_status() -> None:
    runner = _runner()

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "exit_create_workflow", "ask a question instead")

    runner._run_turn = turn  # type: ignore[method-assign]
    ctx = await runner.run("what is a workflow?")
    assert ctx.suggestion == "ask a question instead"
    assert runner._cfg.app_state.workflow_run().status == "exited"


async def test_run_records_failure_and_reports_it_to_the_conversation() -> None:
    runner = _runner(max_attempts=1)

    async def turn(_text: str, **_kwargs: object) -> None:
        return None

    runner._run_turn = turn  # type: ignore[method-assign]
    ctx = await runner.run("author a demo workflow")
    assert "exhausted 1 attempts" in ctx.fail_reason
    assert runner._cfg.app_state.workflow_run().status == "failed"
    append = runner._cfg.conv_store.append_event
    assert isinstance(append, MagicMock)
    assert "create_workflow failed" in str(append.call_args_list[-1])


async def test_run_reports_an_unexpected_error_and_reraises() -> None:
    runner = _runner()

    async def boom(_state: object, _ctx: object) -> None:
        raise RuntimeError("state machine exploded")

    runner._dispatch = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="state machine exploded"):
        await runner.run("author a demo workflow")
    assert runner._cfg.app_state.workflow_run().status == "failed"
    append = runner._cfg.conv_store.append_event
    assert isinstance(append, MagicMock)
    assert "state machine exploded" in str(append.call_args_list[-1])


async def test_run_marks_the_run_failed_and_reraises_on_cancellation() -> None:
    runner = _runner()

    async def turn(_text: str, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    runner._run_turn = turn  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await runner.run("author a demo workflow")
    assert runner._cfg.app_state.workflow_run().status == "failed"


async def test_run_gives_every_run_a_fresh_id_and_shared_memory() -> None:
    runner = _runner(max_attempts=1)

    async def turn(_text: str, **_kwargs: object) -> None:
        return None

    runner._run_turn = turn  # type: ignore[method-assign]
    first = await runner.run("one")
    second = await runner.run("two")
    assert first.run_id != second.run_id
    assert first.shared_memory is not second.shared_memory


async def test_run_loops_generate_after_a_rejection_then_completes(tmp_path: Path) -> None:
    """The repair edge validate → generate is driven entirely by tool calls."""
    runner = _validating_runner(tmp_path)
    rejected = {"done": False}

    async def turn(_text: str, **kwargs: object) -> None:
        tools = _by_name(kwargs["tools"])
        if "finalize_design" in tools:
            await finalize_sample_design(kwargs["tools"])
        elif "mark_generation_complete" in tools:
            source = _STRICT_RUNNER_SOURCE if rejected["done"] else "class Nope:\n    pass\n"
            await _complete_generation(kwargs["tools"], source=source)
        elif "approve_workflow" in tools:
            if rejected["done"]:
                await _call(kwargs["tools"], "approve_workflow", "now it loads")
            else:
                rejected["done"] = True
                await _call(kwargs["tools"], "reject_workflow", "it does not import")

    runner._run_turn = turn  # type: ignore[method-assign]
    ctx = await runner.run("author a demo workflow")

    assert ctx.repair_budget.used == 1
    assert ctx.validation_summary == "now it loads"
    assert runner._cfg.app_state.workflow_run().status == "complete"


# ── runner: resume ────────────────────────────────────────────────────────────


async def test_resume_rejects_a_foreign_context() -> None:
    runner = _runner()
    with pytest.raises(TypeError, match="WorkflowContext"):
        await runner.resume({"intent": "x"})


async def test_resume_rejects_a_legacy_generic_context_instead_of_restarting() -> None:
    runner = _runner()
    with pytest.raises(TypeError, match="legacy generic context"):
        await runner.resume(
            WorkflowContext(intent="author a workflow", run_id="r", workflow_name="create_workflow")
        )


async def test_edits_after_approval_require_a_fresh_workflow_verdict(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)
    assert ctx.authoring_lease is not None
    candidate = Path(ctx.authoring_lease.target_path) / "runner.py"
    first_digest = ctx.package_manifest
    reports: list[str] = []

    async def turn(_text: str, **kwargs: object) -> None:
        reports.append(ctx.validation_report)
        await _call(kwargs["tools"], "approve_workflow", "Reviewed the exact package")
        if len(reports) == 1:
            candidate.write_text(
                _STRICT_RUNNER_SOURCE + "\n# revised after review\n", encoding="utf-8"
            )

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.VALIDATE
    assert ctx.validation_summary == ""
    assert not ctx.validation_evidence
    assert ctx.package_manifest != first_digest
    assert (candidate.parent / ".agenthicc-pending.json").exists()

    assert await runner._validate(ctx) is CreateWorkflowState.SUMMARIZE
    assert len(reports) == 2
    assert ctx.validation_summary == "Reviewed the exact package"


async def test_validate_approves_over_warnings_and_records_them(tmp_path: Path) -> None:
    runner = _validating_runner(tmp_path)
    ctx = _authoring_context(tmp_path)

    async def turn(_text: str, **kwargs: object) -> None:
        await _call(kwargs["tools"], "approve_workflow", "accepting the advice")

    runner._run_turn = turn  # type: ignore[method-assign]
    assert await runner._validate(ctx) is CreateWorkflowState.SUMMARIZE
    warnings = ctx.validation_evidence["warnings"]
    assert isinstance(warnings, list) and warnings, "the fixture must carry a warning"
    assert runner._accepted_warnings(ctx) == warnings
    assert ctx.validation_evidence["errors"] == []
    assert ctx.artifacts["validate"].metadata["ok"] is True
    assert "result: WARNING" in ctx.validation_report
    # The receipt records what was accepted, and the summary phase is told to list it.
    assert ctx.publication["accepted_warnings"] == warnings
    ctx.generation_summary = "wrote demo"
    seen: dict[str, str] = {}

    async def summarize_turn(text: str, **_kwargs: object) -> None:
        seen["text"] = text

    runner._run_turn = summarize_turn  # type: ignore[method-assign]
    assert await runner._summarize(ctx) is CreateWorkflowState.COMPLETE
    assert f"Warnings accepted at publication ({len(warnings)})" in seen["text"]
    assert all(str(warning) in seen["text"] for warning in warnings)
    ctx.state = CreateWorkflowState.COMPLETE
    assert f"Accepted warnings ({len(warnings)})" in ctx.summary


async def test_work_plan_helper_tool_describes_only_queue_operations() -> None:
    result = await _call(make_inspection_tools(), "describe_work_plan_helper")
    assert isinstance(result, dict)
    assert result["module"] == "agenthicc.workflows.phase_plan"
    assert isinstance(result["tools"], list) and len(result["tools"]) == 6
    assert "prompt, a tool, a capability" in str(result["not_offered"])
