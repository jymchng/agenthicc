"""Every built-in workflow resumes from its own checkpoint (PRD-279, G6).

One test, parametrised over the registry's built-in descriptors, so a new
built-in is exercised without anyone adding a test for it.  For each workflow:

1. A run is started with a scripted model and stopped after its first phase
   boundary.  The scripted model stands in for ``_run_agent_turn``, the one
   function through which every built-in's phase turn reaches the provider: it
   plays the workflow's first-phase script (the transition tool a model would call),
   and stops the run, as a killed process would, at the first turn of the
   phase that follows.
2. The checkpoint's context is decoded and encoded again through the
   workflow's codec, and must come back unchanged.
3. The session is reopened from disk.  Recovery rehydrates the run, a fresh
   runner's ``resume()`` is called with the decoded context, and its first
   model turn must be in the saved phase, in the same run.
4. The topology resolved from the checkpoint equals the one the plugin
   resolves, and names only phases the plugin declares.

A built-in with no entry in ``FIRST_PHASE_SCRIPT`` is still run: it is stopped
at its first turn, so its saved phase is its first phase.  That proves less
(a ``resume()`` that restarted the run would also land there), so
``test_every_builtin_scripts_its_first_phase`` fails until the script is added.
No built-in needs a live browser to reach its second phase, so none is exempt.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from agenthicc.config import AgenthiccConfig
from agenthicc.kernel import AppState as KernelAppState
from agenthicc.kernel import Event, EventProcessor, SecurityPolicy, SystemSettings
from agenthicc.plugins.trust import ExtensionTrust, override_extension_trust
from agenthicc.runners.reload import SurfaceHolder
from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
from agenthicc.runners.workflow_handle import WorkflowRunHandle
from agenthicc.runners.workflow_recovery import WorkflowRecoveryCoordinator
from agenthicc.tools.base import tool_name
from agenthicc.tools.surface import ToolSurface, ToolSurfaceHolder
from agenthicc.tui.conversation_store import AppState as TUIAppState
from agenthicc.workflows.checkpoint import (
    context_from_payload,
    context_to_payload,
    resolve_workflow_checkpoint_topology,
)
from agenthicc.workflows.config import WorkflowConfig
from agenthicc.workflows.registry import build_workflow_registry, builtin_workflow_descriptors

if TYPE_CHECKING:
    from agenthicc.workflows.plugin import WorkflowPlugin

pytestmark = pytest.mark.integration

INTENT = "build a small landing page for https://example.com"
BUILTIN_NAMES = tuple(descriptor.name for descriptor in builtin_workflow_descriptors())


@dataclass(frozen=True, slots=True)
class ToolStep:
    """One tool call the scripted model makes."""

    name: str
    arguments: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class FileStep:
    """One file the scripted model writes; ``{run_id}`` in the path is filled in."""

    path: str
    content: str


_PLAN = "1. Add the page. 2. Test it."

#: What a model does to finish each built-in's first phase.
FIRST_PHASE_SCRIPT: dict[str, tuple[ToolStep | FileStep, ...]] = {
    "code_plan": (
        ToolStep("request_plan_approval", {"plan": _PLAN}),
        ToolStep("finalize_plan", {"plan": _PLAN}),
    ),
    "parallel_code_plan": (
        ToolStep("request_plan_approval", {"plan": _PLAN}),
        ToolStep("finalize_plan", {"plan": _PLAN}),
    ),
    "copy_website": (
        ToolStep(
            "submit_target",
            {"url": "https://example.com", "scope": "single page", "pages": "/"},
        ),
    ),
    "create_workflow": (
        # PRD-272: the plan is built phase by phase, then finalized.
        ToolStep("add_phase", {"name": "draft", "objective": "Do the draft work."}),
        ToolStep("add_phase", {"name": "review", "objective": "Do the review work."}),
        ToolStep("set_transition", {"phase": "draft", "outcome": "done", "target": "review"}),
        ToolStep(
            "finalize_design",
            {"summary": "Two phases: draft, then review.", "workflow_name": "demo_flow"},
        ),
    ),
    "goal_flow": (ToolStep("complete_clarification", {"notes": "The request is concrete."}),),
    "create_skills": (
        ToolStep(
            "submit_skills_plan",
            {
                "skills": [
                    {
                        "slug": "demo-skill",
                        "name": "Demo skill",
                        "description": "Does a demonstration.",
                        "when_to_use": ["demo"],
                        "tools": None,
                        "disabled_tools": None,
                        "argument_hints": None,
                        "aliases": None,
                        "support_files": None,
                        "model": None,
                        "model_reason": None,
                        "update": None,
                    }
                ]
            },
        ),
    ),
    "create_tools": (
        ToolStep(
            "submit_tools_plan",
            {
                "tools": [
                    {
                        "name": "demo_tool",
                        "description": "Does a demonstration.",
                        "module": None,
                        "parameters": None,
                        "capabilities": ["read"],
                        "dependencies": None,
                        "network_hosts": None,
                        "requires_confirmation": None,
                        "class_form": None,
                        "update": None,
                    }
                ]
            },
        ),
    ),
    "make_book": (
        FileStep(
            ".agenthicc/make_book/{run_id}/toc.json",
            json.dumps(
                {
                    "title": "A Small Book",
                    "author": "A. Writer",
                    "audience": "engineers",
                    "technical_level": "advanced",
                    "chapters": [
                        {"title": "Beginnings", "outline": "Where the subject starts."},
                        {"title": "Endings", "outline": "Where the subject stops."},
                    ],
                }
            ),
        ),
        ToolStep("submit_toc", {"summary": "Two chapters."}),
    ),
    "reconstruct_site": (
        ToolStep(
            "submit_initial_state",
            {
                "reference_url": "https://example.com",
                "target_directory": "site",
                "constraints": "Next.js",
                "desired_routes": "/",
            },
        ),
    ),
    "site_imitate": (ToolStep("submit_analysis", {"analysis": "A hero section and a footer."}),),
    "ui_ux_pro_max": (
        ToolStep("complete_product_discovery", {"summary": "A dashboard for small teams."}),
    ),
}


class _RunStopped(BaseException):
    """The scripted model stopped the run, as a killed process would.

    It is not an ``Exception``, so no runner converts it into a recorded
    failure: the checkpoint on disk stays the one a dead process leaves.
    """


class ScriptedModel:
    """Stands in for ``_run_agent_turn`` for one run of one workflow."""

    def __init__(self, handle: WorkflowRunHandle, script: tuple[ToolStep | FileStep, ...]) -> None:
        self.handle = handle
        self.script = script
        #: The handle's phase at each turn the workflow asked for.
        self.turn_phases: list[str | None] = []
        self.tool_results: list[object] = []

    async def turn(self, text: str, *args: object, **options: object) -> None:
        del text, args
        phase = self.handle.current_phase
        self.turn_phases.append(phase)
        played = bool(self.tool_results)
        if not self.script or (played and phase != self.turn_phases[0]):
            raise _RunStopped
        if played:
            raise AssertionError(
                f"the first-phase script did not finish phase {phase!r}: {self.tool_results!r}"
            )
        raw_tools = options.get("extra_tools")
        tools = {tool_name(tool): tool for tool in raw_tools} if isinstance(raw_tools, list) else {}
        for step in self.script:
            if isinstance(step, FileStep):
                target = Path.cwd() / step.path.format(run_id=self.handle.run_id)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(step.content, encoding="utf-8")
                continue
            tool = tools.get(step.name)
            assert tool is not None, (
                f"{step.name} is not offered in phase {phase!r}: {sorted(tools)}"
            )
            self.tool_results.append(await tool(**dict(step.arguments)))


@pytest.fixture
async def processor(tmp_path: Path) -> AsyncIterator[EventProcessor]:
    kernel = KernelAppState.create(
        settings=SystemSettings(
            event_log_path=str(tmp_path / "events.jsonl"),
            snapshot_path=str(tmp_path / "snapshot.json"),
        ),
        policy=SecurityPolicy(),
    )
    processor = EventProcessor(initial_state=kernel, persist=False)
    task = asyncio.create_task(processor.run())
    await asyncio.sleep(0)
    yield processor
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _config(
    plugin: type[WorkflowPlugin],
    processor: EventProcessor,
    conversation: SessionConversation,
    handle: WorkflowRunHandle,
) -> WorkflowConfig:
    app = TUIAppState.create()
    return WorkflowConfig(
        conv_store=app.conversation,
        app_state=app,
        processor=processor,
        agent_runner=MagicMock(),
        approval_svc=None,
        cfg=AgenthiccConfig(),
        skills=SurfaceHolder(MappingProxyType({})),
        tool_surface=ToolSurfaceHolder(ToolSurface(0, ())),
        mcp_registry=None,
        mention_cache=MagicMock(),
        agents_registry=MagicMock(),
        params=plugin.build_params({}),
        session_memory=conversation.memory,
        conversation_id=conversation.conversation_id,
        workflow_handle=handle,
    )


def _git_workspace(path: Path) -> Path:
    """A committed repository: ``parallel_code_plan`` plans worktrees from one."""
    path.mkdir()
    (path / "README.md").write_text("# workspace\n", encoding="utf-8")
    identity = ("-c", "user.name=Resume Test", "-c", "user.email=resume@example.invalid")
    for command in (
        ("init", "--quiet", "--initial-branch=main"),
        ("add", "README.md"),
        (*identity, "commit", "--quiet", "-m", "initial"),
    ):
        subprocess.run(("git", "-C", str(path), *command), check=True, capture_output=True)
    return path


def _use_model(monkeypatch: pytest.MonkeyPatch, model: ScriptedModel) -> None:
    import agenthicc.runners.agent_turn as agent_turn
    import agenthicc.workflows.authoring.staged_runner as staged_runner

    monkeypatch.setattr(agent_turn, "_run_agent_turn", model.turn)
    monkeypatch.setattr(staged_runner, "_run_agent_turn", model.turn)


def test_every_builtin_scripts_its_first_phase() -> None:
    """A built-in whose first phase is not scripted is only resumed at its first phase."""
    missing = sorted(set(BUILTIN_NAMES) - set(FIRST_PHASE_SCRIPT))
    stale = sorted(set(FIRST_PHASE_SCRIPT) - set(BUILTIN_NAMES))
    assert not missing, (
        f"add a FIRST_PHASE_SCRIPT entry for {missing}: without one the resume test "
        "saves the first phase, where a resume() that restarted the run would also pass"
    )
    assert not stale, f"FIRST_PHASE_SCRIPT names workflows that are not built in: {stale}"


@pytest.mark.parametrize("workflow_name", BUILTIN_NAMES)
async def test_builtin_workflow_resumes_from_its_checkpoint(
    workflow_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processor: EventProcessor,
) -> None:
    workspace = _git_workspace(tmp_path / "workspace")
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    # The suite trusts pytest's temporary directory by location; an authoring
    # workflow refuses to publish into a trusted location, as it does into
    # ``~/.agenthicc``. Give this run a project that is trusted by record only.
    trust = ExtensionTrust(store_path=tmp_path / "operator" / "trust.json", trusted_roots=())
    with override_extension_trust(trust):
        await _run_stop_and_resume(workflow_name, tmp_path, monkeypatch, processor)


async def _run_stop_and_resume(
    workflow_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processor: EventProcessor,
) -> None:
    registry = build_workflow_registry(load_external=False)
    plugin = registry.get(workflow_name)
    assert plugin is not None
    session_id = f"resume-{workflow_name}"
    run_id = f"run-{workflow_name}"
    journal_path = tmp_path / "conversation.jsonl"
    checkpoint_root = tmp_path / "sessions"

    # ── 1. start a run and stop it after the first phase boundary ────────────
    conversation = SessionConversation.open(
        session_id, max_tokens=10_000, journal_path=journal_path
    )
    try:
        store = WorkflowCheckpointStore(session_id, root=checkpoint_root)
        handle = WorkflowRunHandle.create(
            run_id=run_id,
            workflow=plugin,
            conversation=conversation,
            intent=INTENT,
            checkpoint_store=store,
        )
        first = ScriptedModel(handle, FIRST_PHASE_SCRIPT.get(workflow_name, ()))
        _use_model(monkeypatch, first)
        runner = plugin.build_runner(_config(plugin, processor, conversation, handle), None)
        with pytest.raises(_RunStopped):
            await runner.run(INTENT)
    finally:
        conversation.close()

    checkpoint = WorkflowCheckpointStore(session_id, root=checkpoint_root).load(run_id)
    assert checkpoint is not None, "the run wrote no checkpoint before its first model turn"
    assert checkpoint.status == "running"
    saved_phase = checkpoint.current_phase
    assert saved_phase is not None
    assert saved_phase == first.turn_phases[-1]
    assert checkpoint.context_ready and checkpoint.resumable is True
    if first.script:
        assert all(
            not isinstance(result, dict) or result.get("ok") is not False
            for result in first.tool_results
        ), first.tool_results
        assert saved_phase != first.turn_phases[0], "the script did not leave the first phase"
        assert checkpoint.phase_index >= 1

    # ── 4. the checkpoint's topology is the plugin's ─────────────────────────
    topology = resolve_workflow_checkpoint_topology(plugin, checkpoint.context)
    assert (
        checkpoint.topology_version,
        checkpoint.topology_fingerprint,
        checkpoint.topology_profile,
        checkpoint.topology_phase_names,
    ) == (
        topology.topology_version,
        topology.topology_fingerprint,
        topology.profile,
        topology.phase_names,
    )
    assert set(topology.phase_names) <= set(plugin.phase_names())
    assert topology.index_for(saved_phase) == checkpoint.phase_index

    # ── the process restarts: everything below is read from disk ─────────────
    reopened = SessionConversation.open(session_id, max_tokens=10_000, journal_path=journal_path)
    try:
        # ── 2. the codec round-trips the saved context ───────────────────────
        decoded = context_from_payload(checkpoint.context, memory=reopened.memory, workflow=plugin)
        assert context_to_payload(decoded, workflow=plugin) == checkpoint.context

        # ── 3. a fresh runner re-enters the saved phase of the same run ──────
        coordinator = WorkflowRecoveryCoordinator(
            session_id, checkpoint_store=WorkflowCheckpointStore(session_id, root=checkpoint_root)
        )
        records = coordinator.inspect(workflow_registry=registry, conversation=reopened)
        assert [record.run_id for record in records] == [run_id]
        record = records[0]
        assert record.recoverable, record.display_error
        assert record.interrupted
        resumed = coordinator.rehydrate(
            record, workflow=plugin, conversation=reopened, owner_id="resume-test"
        )
        assert resumed.lifecycle == "paused"
        assert resumed.current_phase == saved_phase
        resumed.mark_resuming()

        second = ScriptedModel(resumed, ())
        _use_model(monkeypatch, second)
        emitted: list[Event] = []
        emit = processor.emit

        async def record_emit(event: Event) -> None:
            emitted.append(event)
            await emit(event)

        monkeypatch.setattr(processor, "emit", record_emit)
        fresh = plugin.build_runner(_config(plugin, processor, reopened, resumed), None)

        async def run_again(intent: str) -> object:
            raise AssertionError(f"resume() started a new run for {intent!r}")

        monkeypatch.setattr(fresh, "run", run_again)
        with pytest.raises(_RunStopped):
            await fresh.resume(resumed.context)

        assert second.turn_phases == [saved_phase]
        assert resumed.run_id == run_id
        assert resumed.current_phase == saved_phase
        assert resumed.topology_fingerprint == checkpoint.topology_fingerprint
        assert coordinator.store.list_run_ids() == [run_id]
        other_runs = [
            (event.type, event.payload.get("run_id"))
            for event in emitted
            if event.payload.get("run_id") not in (None, run_id)
        ]
        assert not other_runs, other_runs
        latest = coordinator.store.load(run_id)
        assert latest is not None
        assert latest.current_phase == saved_phase
        assert latest.revision >= checkpoint.revision
        # The codec still round-trips what the resumed runner wrote.
        again = context_from_payload(latest.context, memory=reopened.memory, workflow=plugin)
        assert type(again) is type(decoded)
        assert context_to_payload(again, workflow=plugin) == latest.context
    finally:
        reopened.close()
