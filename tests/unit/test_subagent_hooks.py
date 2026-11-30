"""SUBAGENT-34: the subagent start/stop hook contract, matcher, registry and loader."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest

from agenthicc.config import SubagentSettings
from agenthicc.plugins.discovery import discover_project_tools
from agenthicc.plugins.trust import ExtensionTrust, override_extension_trust
from agenthicc.subagents.hooks import (
    START_CONTEXT_LIMIT,
    START_CONTEXT_TOTAL_LIMIT,
    StartDecision,
    StopDecision,
    StopEvidence,
    StopOutcome,
    SubagentHook,
    SubagentHookContext,
    extra_run_message,
    hook_matches,
    matching_hooks,
    run_start_hooks,
    run_stop_hooks,
    validate_hook,
)
from agenthicc.subagents.types import DEFAULT_REGISTRY, SubagentTypeRegistry

pytestmark = pytest.mark.unit


def _evidence(**changes: object) -> StopEvidence:
    base = StopEvidence(
        tool_calls=("write_file",),
        changed_paths=("a.py",),
        blocked_calls=(),
        turns=2,
        successful_mutations=1,
        successful_executions=0,
        completion_evidence="mutation",
        has_success_evidence=True,
        extra_run_used=False,
    )
    return dataclasses.replace(base, **changes)  # type: ignore[arg-type]


def _ctx(event: str = "start", agent_type: str = "implementer") -> SubagentHookContext:
    return SubagentHookContext(
        event=event,  # type: ignore[arg-type]
        pool_id="pool-1",
        worker_id="task-0",
        label=f"{agent_type} #1",
        agent_type=agent_type,
        attempt=1,
        depth=1,
        task="do it",
        workflow="",
        workspace="/work",
        evidence=_evidence() if event == "stop" else None,
    )


class _Hook(SubagentHook):
    def __init__(self, name: str, **settings: object) -> None:
        self.name = name
        for key, value in settings.items():
            setattr(self, key, value)


def _plain(text: str) -> str:
    return text


# ── decisions and validation ─────────────────────────────────────────────────


def test_decisions_are_built_by_factories_and_reject_empty_text() -> None:
    assert StartDecision.proceed().context == ""
    assert StartDecision.add_context("layout: src/").context == "layout: src/"
    assert StopDecision.allow().action == "allow"
    assert StopDecision.note("flaky").action == "note"
    assert StopDecision.refuse("tests fail").text == "tests fail"
    for empty in ("", "   "):
        with pytest.raises(ValueError):
            StartDecision.add_context(empty)
        with pytest.raises(ValueError):
            StopDecision.refuse(empty)
        with pytest.raises(ValueError):
            StopDecision.note(empty)
    with pytest.raises(dataclasses.FrozenInstanceError):
        StopDecision.allow().text = "x"  # type: ignore[misc]


def test_a_hook_context_has_no_policy_tool_or_approval_handle() -> None:
    """A hook cannot widen a worker's policy because it is handed none."""
    names = {field.name for field in dataclasses.fields(SubagentHookContext)}
    assert not {"policy", "tools", "tool_surface", "approval", "workspace_access"} & names
    evidence = {field.name for field in dataclasses.fields(StopEvidence)}
    assert not {"text", "result_text", "final_text", "response"} & evidence


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"name": ""}, "name"),
        ({"name": "has space"}, "name"),
        ({"name": "ok", "timeout_s": 0}, "timeout_s"),
        ({"name": "ok", "timeout_s": 601}, "timeout_s"),
        ({"name": "ok", "timeout_s": True}, "timeout_s"),
        ({"name": "ok", "agent_types": ["implementer"]}, "agent_types"),
        ({"name": "ok", "agent_types": ("",)}, "agent_types"),
        ({"name": "ok", "fail_closed": "yes"}, "fail_closed"),
    ],
)
def test_a_malformed_hook_is_rejected_naming_the_problem(
    settings: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_hook(_Hook(**settings))  # type: ignore[arg-type]


def test_only_async_subagent_hooks_validate() -> None:
    class SyncStop(SubagentHook):
        name = "sync"

        def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:  # type: ignore[override]
            return StopDecision.allow()

    with pytest.raises(ValueError, match="async"):
        validate_hook(SyncStop())
    with pytest.raises(ValueError, match="not a SubagentHook"):
        validate_hook(object())
    assert validate_hook(_Hook("fine-1.x")).name == "fine-1.x"


# ── matcher ──────────────────────────────────────────────────────────────────


def test_the_matcher_uses_role_patterns_and_matches_everything_when_empty() -> None:
    everyone = _Hook("all")
    implementers = _Hook("impl", agent_types=("implementer",))
    reviewers = _Hook("rev", agent_types=("review*", "verifier"))
    assert hook_matches(everyone, "anything")
    assert hook_matches(implementers, "implementer") and not hook_matches(implementers, "explorer")
    assert hook_matches(reviewers, "reviewer") and hook_matches(reviewers, "verifier")
    assert not hook_matches(reviewers, "researcher")
    hooks = (everyone, implementers, reviewers)
    assert [h.name for h in matching_hooks(hooks, "implementer")] == ["all", "impl"]
    assert [h.name for h in matching_hooks(hooks, "reviewer")] == ["all", "rev"]


# ── registry ─────────────────────────────────────────────────────────────────


def test_the_registry_keeps_hooks_in_order_replaces_by_name_and_copies_them() -> None:
    registry = SubagentTypeRegistry()
    first, second = _Hook("first"), _Hook("second")
    registry.register_hook(first)
    registry.register_hook(second)
    replacement = _Hook("first", timeout_s=5)
    registry.register_hook(replacement)
    assert [h.name for h in registry.hooks()] == ["first", "second"]
    assert registry.hooks()[0] is replacement  # replaced in place: a project overrides a user hook

    copied = registry.copy()
    copied.register_hook(_Hook("third"))
    assert [h.name for h in registry.hooks()] == ["first", "second"]
    other = SubagentTypeRegistry()
    other.replace_with(copied)
    assert [h.name for h in other.hooks()] == ["first", "second", "third"]
    with pytest.raises(ValueError, match="'bad name'"):
        registry.register_hook(_Hook("bad name"))
    assert DEFAULT_REGISTRY.hooks() == ()


def test_the_hooks_setting_defaults_on_and_round_trips() -> None:
    assert SubagentSettings().hooks is True
    assert SubagentSettings(hooks=False).hooks is False
    with pytest.raises(ValueError, match="subagents.hooks"):
        SubagentSettings(hooks="no")  # type: ignore[arg-type]


def test_the_hooks_setting_is_loaded_from_toml_and_shown(tmp_path: Path) -> None:
    from agenthicc.config import load_config

    config = tmp_path / "agenthicc.toml"
    config.write_text("[subagents]\nhooks = false\n", encoding="utf-8")
    loaded = load_config(config_path=str(config))
    assert loaded.subagents.hooks is False
    assert loaded.redacted_dict()["subagents"]["hooks"] is False  # type: ignore[index]
    config.write_text("[subagents]\nhooks = 'off'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="subagents.hooks"):
        load_config(config_path=str(config))


# ── running start hooks ──────────────────────────────────────────────────────


async def test_start_hooks_add_bounded_hook_authored_context_in_order() -> None:
    class Adds(_Hook):
        def __init__(self, name: str, text: str, **settings: object) -> None:
            super().__init__(name, **settings)
            self._text = text

        async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
            return StartDecision.add_context(self._text)

    class Silent(_Hook):
        pass

    outcome = await run_start_hooks(
        [Adds("one", "layout is src/"), Silent("two"), Adds("three", "x" * 9_000)],
        _ctx(),
        redact=_plain,
    )

    block = outcome.block
    assert block.startswith("\n\n")
    assert block.index('hook "one"') < block.index('hook "three"')
    assert "written by your operator's hook, not by the parent agent" in block
    assert "layout is src/" in block and "[End of hook context]" in block
    assert "more characters dropped" in block  # the long one was cut
    assert len(block) < START_CONTEXT_TOTAL_LIMIT + 1_000
    assert START_CONTEXT_LIMIT < 9_000
    assert [(r.hook, r.decision) for r in outcome.records] == [
        ("one", "context"),
        ("two", "allow"),
        ("three", "context"),
    ]
    assert outcome.closed is None


async def test_start_context_stops_at_the_total_limit() -> None:
    class Big(_Hook):
        async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
            return StartDecision.add_context("y" * START_CONTEXT_LIMIT)

    hooks = [Big(f"big{i}") for i in range(4)]
    outcome = await run_start_hooks(hooks, _ctx(), redact=_plain)
    assert [r.decision for r in outcome.records] == ["context", "context", "allow", "allow"]
    assert "total limit" in outcome.records[-1].text


async def test_a_hook_for_another_role_does_not_run_at_start() -> None:
    ran: list[str] = []

    class Spy(_Hook):
        async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
            ran.append(ctx.agent_type)
            return StartDecision.proceed()

    await run_start_hooks([Spy("spy", agent_types=("verifier",))], _ctx(), redact=_plain)
    assert ran == []


# ── running stop hooks ───────────────────────────────────────────────────────


class _Stop(_Hook):
    def __init__(self, name: str, decision: StopDecision, **settings: object) -> None:
        super().__init__(name, **settings)
        self._decision = decision
        self.seen: list[StopEvidence | None] = []

    async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:
        self.seen.append(ctx.evidence)
        return self._decision


async def _stop(
    hooks: list[SubagentHook],
    *,
    honour: bool = True,
    redact: Callable[[str], str] = _plain,
) -> StopOutcome:
    return await run_stop_hooks(
        hooks,
        _ctx("stop"),
        honour_refusal=honour,
        not_honoured_because="after its extra run",
        redact=redact,
    )


async def test_stop_hooks_allow_note_and_refuse_with_the_evidence() -> None:
    allow = _Stop("allow", StopDecision.allow())
    note = _Stop("note", StopDecision.note("3 tests are flaky"))
    refuse = _Stop("refuse", StopDecision.refuse("pytest fails"))
    never = _Stop("never", StopDecision.refuse("not reached"))

    outcome = await _stop([allow, note, refuse, never])

    assert outcome.refusal is not None
    assert (outcome.refusal.hook, outcome.refusal.reason) == ("refuse", "pytest fails")
    assert outcome.notes == ("note: 3 tests are flaky",)
    assert [(r.hook, r.decision) for r in outcome.records] == [
        ("allow", "allow"),
        ("note", "note"),
        ("refuse", "refuse"),
    ]
    assert never.seen == []  # the first refusal ends the pass
    assert allow.seen == [_evidence()]  # runtime evidence, handed over as it was observed


async def test_a_refusal_that_cannot_be_honoured_is_recorded_and_completes() -> None:
    outcome = await _stop([_Stop("gate", StopDecision.refuse("still red"))], honour=False)
    assert outcome.refusal is None
    (record,) = outcome.records
    assert record.decision == "refuse_not_honoured"
    assert "after its extra run" in record.text and "still red" in record.text
    assert outcome.notes and "refused after its extra run" in outcome.notes[0]


# ── failure behaviour: named reasons, open or closed, never a hang ───────────


class _Broken(_Hook):
    def __init__(self, name: str, how: str, **settings: object) -> None:
        super().__init__(name, **settings)
        self._how = how

    async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision:
        return await self._misbehave()  # type: ignore[return-value]

    async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:
        return await self._misbehave()  # type: ignore[return-value]

    async def _misbehave(self) -> object:
        if self._how == "raise":
            raise RuntimeError("token sk-secret-123 leaked")
        if self._how == "hang":
            await asyncio.sleep(30)
        if self._how == "inner-timeout":
            raise TimeoutError("hook's own subprocess timed out")
        return "not a decision"


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("raise", "hook_error"),
        ("hang", "hook_timeout"),
        ("wrong", "hook_malformed"),
        ("inner-timeout", "hook_error"),
    ],
)
async def test_a_failing_hook_fails_open_with_a_named_reason(how: str, reason: str) -> None:
    broken = _Broken("flaky", how, timeout_s=0.05)

    def scrub(text: str) -> str:
        return text.replace("sk-secret-123", "***")

    start = await run_start_hooks([broken], _ctx(), redact=scrub)
    stop = await _stop([broken], redact=scrub)

    for outcome in (start, stop):
        (record,) = outcome.records
        assert (record.decision, record.reason) == ("failed_open", reason)
        assert "flaky" in record.text and reason in record.text
        assert "sk-secret-123" not in record.text
        assert outcome.closed is None
    assert stop.refusal is None
    assert stop.notes == (f"flaky: failed ({reason}); the completion was not checked",)
    assert "starts without its context" in start.records[0].text


async def test_a_fail_closed_hook_ends_the_pass_with_a_failure() -> None:
    broken = _Broken("gate", "hang", timeout_s=0.05, fail_closed=True)
    after = _Stop("after", StopDecision.allow())

    stop = await _stop([broken, after])
    start = await run_start_hooks([broken], _ctx(), redact=_plain)

    assert stop.closed is not None and start.closed is not None
    assert stop.closed.error_code == "stop_hook_failed"
    assert start.closed.error_code == "start_hook_failed"
    assert "hook_timeout" in stop.closed.message and "fail_closed" in stop.closed.message
    assert [r.decision for r in stop.records] == ["failed_closed"]
    assert after.seen == []


async def test_a_hook_that_hangs_is_cut_off_not_waited_for() -> None:
    loop = asyncio.get_running_loop()
    began = loop.time()
    await _stop([_Broken("slow", "hang", timeout_s=0.1)])
    assert loop.time() - began < 5


async def test_cancellation_is_not_swallowed_as_a_hook_failure() -> None:
    entered = asyncio.Event()

    class Waits(_Hook):
        async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision:
            entered.set()
            await asyncio.sleep(30)
            return StopDecision.allow()

    task = asyncio.create_task(_stop([Waits("waits")]))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_the_extra_run_message_is_marked_as_hook_authored_and_bounded() -> None:
    from agenthicc.subagents.hooks import StopRefusal

    text = extra_run_message(StopRefusal("tests-must-pass", "pytest fails"))
    assert 'subagent stop hook "tests-must-pass"' in text
    assert "not by the parent agent" in text and "pytest fails" in text
    assert "only extra run" in text


# ── loading: SUBAGENT_HOOKS in an extension file, behind the trust gate ──────


_HOOK_FILE = """
from agenthicc.subagents import SubagentHook, StopDecision

class Gate(SubagentHook):
    name = "gate"
    agent_types = ("implementer",)

    async def on_subagent_stop(self, ctx):
        return StopDecision.refuse("not yet")

class Broken(SubagentHook):
    name = "bad name"

SUBAGENT_HOOKS = [Gate(), Broken(), "not a hook"]
"""


def test_a_trusted_extension_file_registers_its_valid_hooks(tmp_path: Path) -> None:
    tools = tmp_path / ".agenthicc" / "tools"
    tools.mkdir(parents=True)
    (tools / "hooks.py").write_text(_HOOK_FILE, encoding="utf-8")
    registry = DEFAULT_REGISTRY.copy()

    found = discover_project_tools(
        project_dir=tmp_path / ".agenthicc", user_dir=tmp_path / "user", subagent_registry=registry
    )

    assert [h.name for h in registry.hooks()] == ["gate"]  # the invalid two were skipped
    (result,) = found.results
    assert result.error is None and [h.name for h in result.subagent_hooks] == ["gate"]
    assert DEFAULT_REGISTRY.hooks() == ()


def test_a_user_hook_is_overridden_by_a_project_hook_of_the_same_name(tmp_path: Path) -> None:
    user_tools = tmp_path / "user" / "tools"
    project_tools = tmp_path / "project" / ".agenthicc" / "tools"
    user_tools.mkdir(parents=True)
    project_tools.mkdir(parents=True)
    template = (
        "from agenthicc.subagents import SubagentHook\n"
        "class H(SubagentHook):\n    name = 'shared'\n    timeout_s = {t}\n"
        "SUBAGENT_HOOKS = [H()]\n"
    )
    (user_tools / "h.py").write_text(template.format(t=11), encoding="utf-8")
    (project_tools / "h.py").write_text(template.format(t=22), encoding="utf-8")
    registry = DEFAULT_REGISTRY.copy()

    discover_project_tools(
        project_dir=tmp_path / "project" / ".agenthicc",
        user_dir=tmp_path / "user",
        subagent_registry=registry,
    )

    (hook,) = registry.hooks()
    assert hook.timeout_s == 22


def test_an_untrusted_project_hook_file_is_never_imported(tmp_path: Path) -> None:
    project = tmp_path / "project"
    tools = project / ".agenthicc" / "tools"
    tools.mkdir(parents=True)
    marker = tmp_path / "imported.txt"
    (tools / "hooks.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n" + _HOOK_FILE,
        encoding="utf-8",
    )
    registry = DEFAULT_REGISTRY.copy()
    trust = ExtensionTrust(store_path=tmp_path / "trust.json", trusted_roots=())

    with override_extension_trust(trust):
        found = discover_project_tools(
            project_dir=project / ".agenthicc",
            user_dir=tmp_path / "user",
            subagent_registry=registry,
        )
        assert registry.hooks() == () and not marker.exists()
        (result,) = found.results
        assert result.untrusted is True

        trust.trust(tools / "hooks.py", kind="tool")
        discover_project_tools(
            project_dir=project / ".agenthicc",
            user_dir=tmp_path / "user",
            subagent_registry=registry,
        )

    assert [h.name for h in registry.hooks()] == ["gate"] and marker.exists()
