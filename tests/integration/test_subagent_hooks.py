"""SUBAGENT-34: a real hook, loaded from an extension file, at real worker boundaries."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._transport import Completion, TokenUsage
from lauren_ai._transport._mock import MockTransport

from agenthicc.agent_tools import AGENT_TOOLS
from agenthicc.plugins.discovery import discover_project_tools
from agenthicc.subagents.replay import replay_pool
from agenthicc.subagents.tool import SubagentToolSelection, make_spawn_subagents_tool
from agenthicc.subagents.transcripts import read_transcript
from agenthicc.subagents.types import DEFAULT_REGISTRY
from agenthicc.tools.surface import ToolSurface
from agenthicc.tools.workspace_access import (
    WorkspaceAccessPolicy,
    WorkspaceScope,
    reset_current_workspace_access,
    set_current_workspace_access,
)
from agenthicc.tui.conversation_store import AppState, ConversationStore
from agenthicc.tui.runtime.mode_manager import build_default_registry
from tests.e2e.self_extension.harness import ModelRequest, reply, tool_call
from tests.subagent_sessions import (
    ScenarioTransport,
    attach,
    send,
    spawn_call,
    tui,
)

pytestmark = pytest.mark.integration

#: A real hook: it looks at the worker's own directory and refuses until a marker file exists.
_GATE = """
from pathlib import Path

from agenthicc.subagents import StartDecision, StopDecision, SubagentHook


class MarkerGate(SubagentHook):
    name = "marker-gate"
    agent_types = ("implementer", "documenter")

    async def on_subagent_start(self, ctx):
        return StartDecision.add_context("House rule: finish by writing RESULT.ok.")

    async def on_subagent_stop(self, ctx):
        evidence = ctx.evidence
        if (Path(ctx.workspace) / "RESULT.ok").exists():
            return StopDecision.note(f"checked after {evidence.turns} turns")
        return StopDecision.refuse("RESULT.ok is missing; write it before you finish")


SUBAGENT_HOOKS = [MarkerGate()]
"""


def _final(text: str, identifier: str) -> Completion:
    return Completion(
        id=identifier,
        model="mock-model",
        content=text,
        tool_calls=[],
        stop_reason="end_turn",
        usage=TokenUsage(input_tokens=3, output_tokens=5),
    )


class _Recorder(MockTransport):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[str] = []

    async def complete(self, messages: list[object], **kwargs: object) -> object:  # type: ignore[override]
        self.requests.append(repr(messages))
        return await super().complete(messages, **kwargs)  # type: ignore[arg-type]


async def test_a_worker_is_refused_once_runs_a_visible_extra_turn_then_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    tools = project / ".agenthicc" / "tools"
    tools.mkdir(parents=True)
    (tools / "gate.py").write_text(_GATE, encoding="utf-8")
    monkeypatch.chdir(project)
    registry = DEFAULT_REGISTRY.copy()
    discover_project_tools(
        project_dir=project / ".agenthicc", user_dir=tmp_path / "user", subagent_registry=registry
    )
    assert [hook.name for hook in registry.hooks()] == ["marker-gate"]

    state = AppState.create()
    state.active_mode.set(build_default_registry().get("Yolo"))
    access = WorkspaceAccessPolicy(WorkspaceScope.create(project), mode_provider=state.active_mode)
    transport = _Recorder()
    transport.queue_tool_use(
        "write_file", {"path": "notes.txt", "content": "notes"}, tool_use_id="w1"
    )
    transport.queue_response(_final("Wrote the notes.", "first-final"))
    transport.queue_tool_use("write_file", {"path": "RESULT.ok", "content": "ok"}, tool_use_id="w2")
    transport.queue_response(_final("Wrote the notes and RESULT.ok.", "second-final"))
    kernel: list[object] = []

    async def emit(event: object) -> None:
        kernel.append(event)

    async def drain() -> None:
        return None

    store = ConversationStore()
    spawn = make_spawn_subagents_tool(
        AgentRunnerBase(transport=transport),
        "mock-model",
        SubagentToolSelection(ToolSurface(0, tuple(AGENT_TOOLS))),
        app_state=state,
        workspace_access=access,
        registry=registry,
        conversation_id="conv",
        parent_run_id="turn-1",
        conv_store=store,
        processor=SimpleNamespace(emit=emit, drain=drain),  # type: ignore[arg-type]
    )
    token = set_current_workspace_access(access)
    try:
        outcome = await spawn(tasks=[{"type": "implementer", "task": "write the notes"}])  # type: ignore[operator]
    finally:
        reset_current_workspace_access(token)

    # The worker was refused, ran one more turn on its own conversation, and completed.
    assert outcome["ok"] is True
    assert (project / "notes.txt").exists() and (project / "RESULT.ok").read_text() == "ok"
    assert len(transport.requests) == 4
    assert "House rule: finish by writing RESULT.ok." in transport.requests[0]
    assert "RESULT.ok is missing; write it before you finish" in transport.requests[2]
    assert "Wrote the notes and RESULT.ok." in str(outcome["results"])
    # The parent is told the hook's note, next to what the runtime observed.
    assert "marker-gate: checked after" in str(outcome["results"])
    # Visible, counted and recorded.
    decided = [e for e in kernel if getattr(e, "event_type", "") == "SubagentHookDecided"]
    assert [e.payload["decision"] for e in decided] == [  # type: ignore[attr-defined]
        "context",
        "refuse",
        "note",
    ]
    pool_id = str(outcome["pool_id"])
    assert pool_id


async def test_a_replay_of_the_pool_shows_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenthicc.subagents.hooks import StopDecision, SubagentHook
    from agenthicc.subagents.pool import SubagentPool, SubagentTask
    from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec

    class Once(SubagentHook):
        name = "once"

        async def on_subagent_stop(self, ctx):  # type: ignore[no-untyped-def]
            if ctx.evidence is not None and not ctx.evidence.extra_run_used:
                return StopDecision.refuse("add a summary line")
            return StopDecision.allow()

    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(name="researcher", allowed_tools=frozenset(), system_prompt="R")
    )
    registry.register_hook(Once())
    transport = _Recorder()
    transport.queue_response(_final("draft", "a"))
    transport.queue_response(_final("draft with summary", "b"))
    pool = SubagentPool(
        [SubagentTask("task-0", "researcher", "research")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, ()),
        app_state=AppState.create(),
        registry=registry,
        transcript_root=tmp_path,
        conv_store=ConversationStore(),
        retry_config=None,
    )
    await pool.run()

    timeline = replay_pool(pool.pool_id, journal=None, transcripts_root=tmp_path)

    lines = [entry.text for entry in timeline.entries if entry.kind == "hook_decided"]
    assert any("refused completion: add a summary line" in line for line in lines)
    events = read_transcript(tmp_path / pool.pool_id / "task-0.jsonl")
    assert [e.decision for e in events if e.kind == "hook_decided"] == ["allow", "refuse", "allow"]


# ── a workflow-phase subagent runs its hooks (real workflow, scripted provider) ──


async def test_a_workflow_phase_worker_runs_its_start_and_stop_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenthicc.subagents.hooks import StartDecision, StopDecision, SubagentHook
    from agenthicc.workflows.plugin import PhaseRole, PhaseSpec, WorkflowPlugin

    class Generate(WorkflowPlugin):
        name = "phase_hook_fixture"
        phases = [
            PhaseSpec("generate", agent_type=PhaseRole.EXECUTOR, require_explicit_completion=True)
        ]

    class V2Gate(SubagentHook):
        name = "v2-gate"
        agent_types = ("documenter",)

        def __init__(self) -> None:
            self.contexts: list[str] = []
            self.workspaces: list[str] = []

        async def on_subagent_start(self, ctx):  # type: ignore[no-untyped-def]
            self.contexts.append(ctx.agent_type)
            return StartDecision.add_context("Documents end with v2.")

        async def on_subagent_stop(self, ctx):  # type: ignore[no-untyped-def]
            self.workspaces.append(ctx.workspace)
            if (Path(ctx.workspace) / "governed.txt").read_text(encoding="utf-8") != "v2":
                return StopDecision.refuse("governed.txt must say v2")
            return StopDecision.allow()

    gate = V2Gate()
    async with tui(tmp_path, monkeypatch) as session:
        session._ctx.subagent_registry.register_hook(gate)
        worker_seen: list[ModelRequest] = []

        async def worker(request: ModelRequest) -> Completion:
            worker_seen.append(request)
            written = request.contains("tool_result")
            if not written:
                return tool_call(
                    "write_file", {"path": "governed.txt", "content": "v1"}, use_id="write-1"
                )
            if request.contains("Message from subagent stop hook"):
                if request.contains("write-2"):
                    return reply("Rewrote it to v2.")
                return tool_call(
                    "write_file", {"path": "governed.txt", "content": "v2"}, use_id="write-2"
                )
            return reply("Wrote v1.")

        async def main(request: ModelRequest, sequence: int) -> Completion:
            if sequence == 1:
                return spawn_call(kind="documenter")
            if sequence == 2:
                return reply("Waiting for the worker.")
            if sequence == 3:
                (pool,) = session._install_subagent_notices().registry.handles()  # type: ignore[union-attr]
                return tool_call(
                    "collect_subagent_results", {"pool_id": pool.pool_id}, use_id="collect"
                )
            if sequence == 4:
                return tool_call("mark_execute_complete", {"summary": "done"})
            return reply("Complete.")

        script = ScenarioTransport(main, worker)
        attach(session, script)
        session._wf_config_base = replace(
            session._wf_config_base, agent_runner=session._ctx.agent_runner
        )
        session._ctx.workflow_registry.register(Generate)
        assert session.route(f"/workflow {Generate.name}")
        task = await send(session, "Document it in a workflow.")
        async with asyncio.timeout(60):
            await task

    governed = tmp_path / "project" / "governed.txt"
    assert governed.read_text(encoding="utf-8") == "v2"
    assert gate.contexts == ["documenter"]
    assert len(gate.workspaces) == 2  # the refusal, then the allow after the one extra run
    first_request = worker_seen[0]
    assert first_request.contains("Documents end with v2.")
    assert any(r.contains("governed.txt must say v2") for r in worker_seen[1:])
