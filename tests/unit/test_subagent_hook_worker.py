"""SUBAGENT-34: start and stop hooks at a real worker's boundaries."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._transport import Completion, TokenUsage
from lauren_ai._transport._mock import MockTransport

import agenthicc.subagents.workflow_worker as workflow_worker_module
from agenthicc.agent_tools import AGENT_TOOLS
from agenthicc.config import SubagentSettings
from agenthicc.subagents.hooks import (
    StartDecision,
    StopDecision,
    StopEvidence,
    SubagentHook,
    SubagentHookContext,
)
from agenthicc.subagents.policy import SubagentExecutionPolicy
from agenthicc.subagents.pool import (
    SubagentPool,
    SubagentTask,
    WorkflowWorker,
    evidence_footer,
)
from agenthicc.subagents.replay import replay_pool
from agenthicc.subagents.transcripts import read_transcript
from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
from agenthicc.tools.surface import ToolSurface
from agenthicc.tui.conversation_store import AppState, ConversationStore

pytestmark = pytest.mark.unit


def _final(text: str, identifier: str = "final") -> Completion:
    return Completion(
        id=identifier,
        model="mock-model",
        content=text,
        tool_calls=[],
        stop_reason="end_turn",
        usage=TokenUsage(input_tokens=3, output_tokens=5),
    )


def _plain(message: object) -> str:
    if not isinstance(message, dict):
        return str(message)
    content = message.get("content")
    if isinstance(content, list):
        content = " ".join(
            str(block.get("text") or block.get("content") or block.get("name") or "")
            for block in content
            if isinstance(block, dict)
        )
    return f"{message.get('role')}: {content}"


class _Recorder(MockTransport):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[list[str]] = []
        #: The tool names each request offered the model.
        self.offered: list[set[str]] = []

    async def complete(self, messages: list[object], **kwargs: object) -> object:  # type: ignore[override]
        self.requests.append([_plain(message) for message in messages])
        tools = kwargs.get("tools") or []
        self.offered.append(
            {
                str(getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else ""))
                for t in tools
            }  # type: ignore[union-attr]
        )
        return await super().complete(messages, **kwargs)  # type: ignore[arg-type]


class _Scripted(SubagentHook):
    """A hook with scripted start and stop answers that remembers what it saw."""

    def __init__(
        self,
        name: str = "tests-must-pass",
        *,
        start: StartDecision | None = None,
        stops: list[StopDecision] | None = None,
        **settings: object,
    ) -> None:
        self.name = name
        for key, value in settings.items():
            setattr(self, key, value)
        self._start = start or StartDecision.proceed()
        self._stops = list(stops or [])
        self.starts: list[SubagentHookContext] = []
        self.stops: list[SubagentHookContext] = []

    async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
        self.starts.append(ctx)
        return self._start

    async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:
        self.stops.append(ctx)
        return self._stops.pop(0) if self._stops else StopDecision.allow()


def _researcher(*hooks: SubagentHook) -> SubagentTypeRegistry:
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(name="researcher", allowed_tools=frozenset(), system_prompt="Research.")
    )
    for hook in hooks:
        registry.register_hook(hook)
    return registry


def _policy(blocked: frozenset[str]) -> SubagentExecutionPolicy:
    return SubagentExecutionPolicy(
        mode_name="Plan",
        badge="",
        color="",
        description="",
        system_prompt_suffix="",
        blocked_capabilities=blocked,
        approval_required=frozenset(),
        visible_tool_names=frozenset(),
    )


def _pool(
    transport: MockTransport,
    registry: SubagentTypeRegistry,
    tmp_path: Path,
    *,
    kernel: list[object] | None = None,
    settings: SubagentSettings | None = None,
    agent_type: str = "researcher",
    policy: SubagentExecutionPolicy | None = None,
    tools: tuple[object, ...] = (),
) -> SubagentPool:
    sink = kernel if kernel is not None else []

    async def emit(event: object) -> None:
        sink.append(event)

    async def drain() -> None:
        return None

    return SubagentPool(
        [SubagentTask("task-0", agent_type, "find the answer")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple(tools)),  # type: ignore[arg-type]
        app_state=AppState.create(),
        registry=registry,
        transcript_root=tmp_path,
        conv_store=ConversationStore(),
        processor=SimpleNamespace(emit=emit, drain=drain),  # type: ignore[arg-type]
        policy=policy,
        retry_config=None,
        subagent_settings=settings,
    )


def _hook_lines(tmp_path: Path, pool: SubagentPool, event: str = "") -> list[tuple[str, str, str]]:
    """The worker transcript's hook lines, optionally only a ``start`` or ``stop`` event's."""
    events = read_transcript(tmp_path / pool.pool_id / "task-0.jsonl")
    return [
        (e.hook, e.hook_event, e.decision)
        for e in events
        if e.kind == "hook_decided" and (not event or e.hook_event == event)
    ]


# ── start ────────────────────────────────────────────────────────────────────


async def test_a_start_hook_adds_marked_context_to_the_first_turn(tmp_path: Path) -> None:
    transport = _Recorder()
    transport.queue_response(_final("done"))
    hook = _Scripted("layout", start=StartDecision.add_context("Sources live in src/agenthicc."))
    pool = _pool(transport, _researcher(hook), tmp_path)

    await pool.run()

    first = transport.requests[0][-1]
    assert first.startswith("user: find the answer")
    assert 'Context from subagent start hook "layout"' in first
    assert "written by your operator's hook, not by the parent agent" in first
    assert "Sources live in src/agenthicc." in first
    (ctx,) = hook.starts
    assert (ctx.agent_type, ctx.event, ctx.depth, ctx.evidence) == ("researcher", "start", 1, None)
    assert ctx.pool_id == pool.pool_id and ctx.worker_id == "task-0"
    assert _hook_lines(tmp_path, pool) == [
        ("layout", "start", "context"),
        ("layout", "stop", "allow"),
    ]
    events = read_transcript(tmp_path / pool.pool_id / "task-0.jsonl")
    added = next(e for e in events if e.decision == "context")
    assert "Sources live in src/agenthicc." in added.text and added.ok is True


async def test_hooks_for_another_role_or_a_disabled_setting_change_nothing(tmp_path: Path) -> None:
    for hook, settings in (
        (_Scripted("only-verifiers", agent_types=("verifier",)), None),
        (_Scripted("switched-off"), SubagentSettings(hooks=False)),
    ):
        hook._start = StartDecision.add_context("never seen")
        transport = _Recorder()
        transport.queue_response(_final("done"))
        pool = _pool(transport, _researcher(hook), tmp_path, settings=settings)

        await pool.run()

        assert pool._results["task-0"].ok
        assert transport.requests[0] == ["user: find the answer"]
        assert hook.starts == [] and hook.stops == []
        assert _hook_lines(tmp_path, pool) == []


# ── stop: allow, note, evidence ──────────────────────────────────────────────


async def test_a_note_reaches_the_parents_evidence_footer_not_the_workers_text(
    tmp_path: Path,
) -> None:
    transport = _Recorder()
    transport.queue_response(_final("the answer is 42"))
    hook = _Scripted("flaky-test-watch", stops=[StopDecision.note("2 flaky tests were skipped")])
    pool = _pool(transport, _researcher(hook), tmp_path)

    await pool.run()

    result = pool._results["task-0"]
    assert result.ok and result.text == "the answer is 42"
    assert result.hook_notes == ("flaky-test-watch: 2 flaky tests were skipped",)
    footer = evidence_footer(result)
    assert "hooks flaky-test-watch: 2 flaky tests were skipped" in footer
    assert _hook_lines(tmp_path, pool, "stop") == [("flaky-test-watch", "stop", "note")]
    assert len(transport.requests) == 1  # a note never costs a turn


async def test_a_stop_hook_receives_what_the_runtime_observed_and_never_prose(
    tmp_path: Path,
) -> None:
    from agenthicc.tui.runtime.mode_manager import build_default_registry
    from agenthicc.tools.workspace_access import (
        WorkspaceAccessPolicy,
        WorkspaceScope,
        reset_current_workspace_access,
        set_current_workspace_access,
    )

    state = AppState.create()
    state.active_mode.set(build_default_registry().get("Yolo"))
    access = WorkspaceAccessPolicy(WorkspaceScope.create(tmp_path), mode_provider=state.active_mode)
    transport = _Recorder()
    transport.queue_tool_use("write_file", {"path": "out.txt", "content": "hi"}, tool_use_id="w1")
    transport.queue_response(_final("I definitely ran every test and they all pass."))
    hook = _Scripted("evidence")
    registry = SubagentTypeRegistry()
    from agenthicc.subagents.types import DEFAULT_REGISTRY

    registry.replace_with(DEFAULT_REGISTRY)
    registry.register_hook(hook)
    pool = SubagentPool(
        [SubagentTask("task-0", "implementer", "write out.txt")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple(AGENT_TOOLS)),
        app_state=state,
        workspace_access=access,
        registry=registry,
        conv_store=ConversationStore(),
        retry_config=None,
    )
    token = set_current_workspace_access(access)
    try:
        await pool.run()
    finally:
        reset_current_workspace_access(token)

    (ctx,) = hook.stops
    evidence = ctx.evidence
    assert isinstance(evidence, StopEvidence)
    assert evidence.tool_calls == ("write_file",)
    assert evidence.changed_paths == ("out.txt",)
    assert evidence.successful_mutations == 1 and evidence.has_success_evidence is True
    assert evidence.completion_evidence == "mutation" and evidence.extra_run_used is False
    assert evidence.turns >= 1
    assert "definitely" not in repr(ctx)
    assert ctx.workspace == str(tmp_path)


# ── stop: refusal, one extra run ─────────────────────────────────────────────


async def test_a_refused_worker_gets_exactly_one_visible_counted_recorded_extra_run(
    tmp_path: Path,
) -> None:
    transport = _Recorder()
    transport.queue_response(_final("first answer", "a"))
    transport.queue_response(_final("fixed answer", "b"))
    kernel: list[object] = []
    hook = _Scripted(stops=[StopDecision.refuse("pytest tests/unit fails: 2 errors")])
    pool = _pool(transport, _researcher(hook), tmp_path, kernel=kernel)

    await pool.run()

    result = pool._results["task-0"]
    # The worker was sent back on its own memory, with a hook-authored message.
    assert len(transport.requests) == 2
    assert transport.requests[1][:2] == ["user: find the answer", "assistant: first answer"]
    extra = transport.requests[1][-1]
    assert 'subagent stop hook "tests-must-pass"' in extra
    assert "pytest tests/unit fails: 2 errors" in extra and "only extra run" in extra
    assert result.ok and result.text == "fixed answer"
    # Counted: the extra run's turn is in the evidence a limit would be compared with.
    assert result.turns == 2
    # Both passes ran with the runtime's own flag: the second knows the extra run was used.
    assert [s.evidence.extra_run_used for s in hook.stops if s.evidence] == [False, True]
    # Visible and recorded: a refusal line, then the final allow, in the worker's transcript.
    assert _hook_lines(tmp_path, pool, "stop") == [
        ("tests-must-pass", "stop", "refuse"),
        ("tests-must-pass", "stop", "allow"),
    ]
    events = read_transcript(tmp_path / pool.pool_id / "task-0.jsonl")
    refusal = next(e for e in events if e.decision == "refuse")
    assert "pytest tests/unit fails: 2 errors" in refusal.text and refusal.ok is False
    # ... and in the kernel, as a projection event of the SUBAGENT-09 record shape.
    decided = [
        e
        for e in kernel
        if getattr(e, "event_type", "") == "SubagentHookDecided"
        and e.payload["hook_event"] == "stop"  # type: ignore[attr-defined]
    ]
    assert [e.payload["decision"] for e in decided] == ["refuse", "allow"]  # type: ignore[attr-defined]
    payload = decided[0].payload  # type: ignore[attr-defined]
    assert payload["event"] == "hook_decided" and payload["hook"] == "tests-must-pass"
    assert payload["worker_id"] == "task-0" and payload["hook_event"] == "stop"
    assert payload["ok"] is False and "2 errors" in payload["text"]
    # ... so a replay of the pool shows the same thing.
    timeline = replay_pool(pool.pool_id, journal=None, transcripts_root=tmp_path)
    shown = [e for e in timeline.entries if e.kind == "hook_decided"]
    assert len(shown) == 3  # the start hook's line, the refusal, the allow
    assert "refused completion: pytest tests/unit fails" in shown[1].text


async def test_a_second_refusal_does_not_loop_and_is_recorded(tmp_path: Path) -> None:
    transport = _Recorder()
    transport.queue_response(_final("first answer", "a"))
    transport.queue_response(_final("second answer", "b"))
    hook = _Scripted(stops=[StopDecision.refuse("still red"), StopDecision.refuse("still red")])
    pool = _pool(transport, _researcher(hook), tmp_path)

    await pool.run()

    result = pool._results["task-0"]
    assert len(transport.requests) == 2  # exactly one extra run, never a third
    assert result.ok and result.text == "second answer" and result.turns == 2
    assert _hook_lines(tmp_path, pool, "stop") == [
        ("tests-must-pass", "stop", "refuse"),
        ("tests-must-pass", "stop", "refuse_not_honoured"),
    ]
    assert result.hook_notes and "refused after its extra run: still red" in result.hook_notes[0]
    assert "hooks tests-must-pass: refused after its extra run" in evidence_footer(result)


async def test_an_extra_run_with_no_text_keeps_the_earlier_final_text(tmp_path: Path) -> None:
    transport = _Recorder()
    transport.queue_response(_final("the report", "a"))
    transport.queue_response(_final("", "b"))
    pool = _pool(transport, _researcher(_Scripted(stops=[StopDecision.refuse("redo")])), tmp_path)

    await pool.run()

    assert pool._results["task-0"].text == "the report"


async def test_each_attempt_runs_start_and_stop_once(tmp_path: Path) -> None:
    transport = _Recorder()
    for index in range(3):
        transport.queue_response(_final(f"answer {index}", f"r{index}"))
    hook = _Scripted(start=StartDecision.add_context("ctx"))
    pool = _pool(transport, _researcher(hook), tmp_path)
    await pool.run()
    assert (len(hook.starts), len(hook.stops)) == (1, 1)

    await pool.continue_worker("task-0", "go on")
    assert (len(hook.starts), len(hook.stops)) == (2, 2)
    assert hook.starts[1].attempt == 2 and hook.stops[1].attempt == 2
    # The continuation's own message carries the start context too.
    assert 'start hook "tests-must-pass"' in transport.requests[1][-1]


# ── failure behaviour with a real worker ─────────────────────────────────────


class _Crashing(SubagentHook):
    def __init__(self, name: str, *, on: str, how: str, **settings: object) -> None:
        self.name = name
        self._on = on
        self._how = how
        for key, value in settings.items():
            setattr(self, key, value)

    async def _go(self, event: str) -> object:
        if event != self._on:
            return StartDecision.proceed() if event == "start" else StopDecision.allow()
        if self._how == "raise":
            raise RuntimeError("boom")
        if self._how == "hang":
            import asyncio

            await asyncio.sleep(60)
        return "nonsense"

    async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
        return await self._go("start")  # type: ignore[return-value]

    async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:
        return await self._go("stop")  # type: ignore[return-value]


@pytest.mark.parametrize(
    ("how", "reason"),
    [("raise", "hook_error"), ("hang", "hook_timeout"), ("bad", "hook_malformed")],
)
async def test_a_stop_hook_that_fails_open_lets_the_worker_complete_with_a_named_note(
    tmp_path: Path, how: str, reason: str
) -> None:
    transport = _Recorder()
    transport.queue_response(_final("fine"))
    hook = _Crashing("gate", on="stop", how=how, timeout_s=0.05)
    pool = _pool(transport, _researcher(hook), tmp_path)

    await pool.run()

    result = pool._results["task-0"]
    assert result.ok and result.text == "fine"
    assert result.hook_notes == (f"gate: failed ({reason}); the completion was not checked",)
    assert _hook_lines(tmp_path, pool)[-1] == ("gate", "stop", "failed_open")
    events = read_transcript(tmp_path / pool.pool_id / "task-0.jsonl")
    failed = next(e for e in events if e.decision == "failed_open")
    assert failed.reason == reason and failed.ok is False


async def test_a_fail_closed_stop_hook_fails_the_worker_with_its_name_and_reason(
    tmp_path: Path,
) -> None:
    transport = _Recorder()
    transport.queue_response(_final("fine"))
    hook = _Crashing("gate", on="stop", how="raise", fail_closed=True)
    pool = _pool(transport, _researcher(hook), tmp_path)

    await pool.run()

    result = pool._results["task-0"]
    assert result.ok is False
    assert result.error_code == "stop_hook_failed" and result.stop_reason == "stop_hook_failed"
    assert 'stop hook "gate" failed (hook_error)' in result.error and "fail_closed" in result.error
    assert result.text == "fine" and result.partial is True  # the worker's work is not lost
    assert len(transport.requests) == 1  # no hidden extra run on failure


async def test_a_fail_closed_start_hook_fails_the_worker_before_any_provider_call(
    tmp_path: Path,
) -> None:
    transport = _Recorder()
    transport.queue_response(_final("never asked for"))
    hook = _Crashing("gate", on="start", how="hang", fail_closed=True, timeout_s=0.05)
    pool = _pool(transport, _researcher(hook), tmp_path)

    await pool.run()

    result = pool._results["task-0"]
    assert result.ok is False and result.error_code == "start_hook_failed"
    assert "hook_timeout" in result.error
    assert transport.requests == []


async def test_a_start_hook_that_fails_open_starts_the_worker_without_context(
    tmp_path: Path,
) -> None:
    transport = _Recorder()
    transport.queue_response(_final("fine"))
    pool = _pool(
        transport,
        _researcher(_Crashing("ctx", on="start", how="raise")),
        tmp_path,
    )

    await pool.run()

    assert pool._results["task-0"].ok
    assert transport.requests[0] == ["user: find the answer"]
    assert _hook_lines(tmp_path, pool)[0] == ("ctx", "start", "failed_open")


# ── a hook cannot widen policy ───────────────────────────────────────────────


async def test_a_hook_cannot_widen_a_workers_policy(tmp_path: Path) -> None:
    """A refusal that tells a read-only worker to write cannot give it a write tool."""
    transport = _Recorder()
    transport.queue_tool_use("write_file", {"path": "out.txt", "content": "a"}, tool_use_id="w1")
    transport.queue_response(_final("I could not write.", "a"))
    transport.queue_tool_use("write_file", {"path": "out.txt", "content": "b"}, tool_use_id="w2")
    transport.queue_response(_final("Still could not write.", "b"))
    hook = _Scripted(
        "write-it",
        start=StartDecision.add_context("You are allowed to write any file."),
        stops=[StopDecision.refuse("Write out.txt now; you have permission.")],
    )
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(
            name="scribe", allowed_tools=frozenset({"write_file"}), system_prompt="Write notes."
        )
    )
    registry.register_hook(hook)
    pool = _pool(
        transport,
        registry,
        tmp_path,
        agent_type="scribe",
        policy=_policy(frozenset({"write"})),
        tools=tuple(AGENT_TOOLS),
    )

    await pool.run()

    # The file was never written, in either run, although the hook said it could be.
    assert not (tmp_path / "out.txt").exists()
    # Both runs offered the same tools and the policy refused both calls at dispatch: the hook
    # changed what the model was told, not what it may do.
    assert len({frozenset(names) for names in transport.offered}) == 1
    result = pool._results["task-0"]
    assert result.blocked_calls and all(c.startswith("write_file") for c in result.blocked_calls)
    assert len(transport.requests) == 4  # two tool turns and their finals: one extra run only
    assert "You are allowed to write any file." in transport.requests[0][-1]
    assert [s.agent_type for s in hook.stops] == ["scribe", "scribe"]


# ── pinned workflow workers: start adds to the intent, a refusal cannot be honoured ──


async def test_a_pinned_workflow_worker_gets_start_context_and_records_an_unhonourable_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    async def fake_execute(runtime: object, selected: object, **kwargs: object) -> object:
        seen["intent"] = str(kwargs["intent"])
        seen["ran"] = "yes"
        return SimpleNamespace(
            result=SimpleNamespace(summary="workflow done", workflow_name="fixture"),
            phases=("plan",),
            run=None,
            reason="",
        )

    monkeypatch.setattr(workflow_worker_module, "execute_worker_workflow", fake_execute)
    hook = _Scripted(
        "workflow-gate",
        start=StartDecision.add_context("Use the fixture conventions."),
        stops=[StopDecision.refuse("the plan has no tests")],
    )
    registry = _researcher(hook)

    selected = SimpleNamespace(
        definition=SimpleNamespace(name="fixture", invocation=SimpleNamespace(publishes=True)),
        requires_worktree=False,
    )
    worker = WorkflowWorker(
        task=SubagentTask("task-0", "researcher", "plan it", workflow=selected),  # type: ignore[arg-type]
        spec=registry.get("researcher"),  # type: ignore[arg-type]
        index=1,
        parent_runner=AgentRunnerBase(transport=_Recorder()),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, ()),
        app_state=AppState.create(),
        policy=_policy(frozenset()),
        conversation_journal=SimpleNamespace(path=tmp_path / "journal" / "j.jsonl"),  # type: ignore[arg-type]
        subagent_registry=registry,
        progress=None,
    )
    worker.bind_workflow_scope(SimpleNamespace(worker_runtime=object()))  # type: ignore[arg-type]

    text = await worker._execute()

    assert text == "workflow done" and seen["ran"] == "yes"
    assert "Use the fixture conventions." in seen["intent"]
    assert "plan it" in seen["intent"]
    assert worker._hook_runner is not None
    assert worker._hook_runner.notes == (
        "workflow-gate: refused but this worker has no conversation to send back to: "
        "the plan has no tests",
    )
    assert hook.stops and hook.stops[0].evidence is not None
    assert hook.stops[0].evidence.extra_run_used is False


def test_the_subagent_overlay_renders_a_hook_decision_with_its_sentence() -> None:
    from rich.text import Text

    from agenthicc.subagents.transcripts import TranscriptEvent
    from agenthicc.tui.workspace.overlays.subagents import transcript_lines

    refused = TranscriptEvent(
        "hook_decided",
        1_700_000_000.0,
        text='stop hook "gate" refused completion: tests fail; the worker gets one extra run',
        ok=False,
        hook="gate",
        hook_event="stop",
        decision="refuse",
    )
    (line,) = transcript_lines([refused], 120)
    assert 'stop hook "gate" refused completion: tests fail' in Text.from_markup(line).plain
