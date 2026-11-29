"""PRD-267: ``--effort``, ``/effort`` and ``[execution] effort`` through a real session and turn.

The session is assembled by ``_build_session_context`` (the real boundary, no
network), ``/effort`` runs through its real handler and ``TUISession.set_effort``,
and the request that reaches the provider is read off a ``MockTransport``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._memory import ShortTermMemory
from lauren_ai._signals import SignalBus
from lauren_ai._transport import Completion, TokenUsage
from lauren_ai._transport._mock import MockTransport
from rich.console import Console

from agenthicc.commands.builtins import _cmd_effort
from agenthicc.commands.command import CommandContext
from agenthicc.kernel import AppState, EventProcessor, SecurityPolicy, SystemSettings
from agenthicc.runners.agent_turn import _run_agent_turn
from agenthicc.runners.tui_session import TUISession
from agenthicc.tui.conversation_store import AppState as TUIAppState

pytestmark = pytest.mark.integration


@pytest.fixture
def session_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The real session assembly boundary without a network call (see test_tui_session_coverage)."""
    from agenthicc.agents import registry as agents_registry
    from agenthicc.agents.registry import AgentsRegistry
    from agenthicc.commands import plugin_loader
    from agenthicc.commands.plugin_loader import CommandPluginSet
    from agenthicc.memory import journal as memory_journal
    from agenthicc.memory import layers
    from agenthicc.plugins import discovery
    from agenthicc.plugins.discovery import PluginToolSet
    from agenthicc.runners import tui_session
    from agenthicc.session_service import SessionService
    from agenthicc.skills import bootstrap, loader
    from agenthicc.skills.loader import SkillDiscoveryResult
    from agenthicc.workflows import registry as workflows_registry
    from agenthicc.workflows.plugin import WorkflowPlugin
    from agenthicc.workflows.registry import WorkflowRegistry

    root = tmp_path / "sessions"
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "agenthicc.config.USER_CONFIG_CANDIDATES", [home / ".agenthicc" / "agenthicc.toml"]
    )
    monkeypatch.setattr(tui_session, "_SESSIONS_DIR", root)
    monkeypatch.setattr("agenthicc.tui.runtime.session_log._SESSIONS_DIR", root)
    monkeypatch.setattr("agenthicc.tui.runtime.session_log._SESSION_INDEX", root / "index.json")
    monkeypatch.setattr(memory_journal, "_SESSIONS_DIR", root)
    monkeypatch.setattr(
        "agenthicc.session_service.SessionService",
        lambda: SessionService(store_root=root / "service"),
    )
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(tui_session, "_build_agent_runner", lambda *args, **kwargs: None)
    monkeypatch.setattr(bootstrap, "bootstrap_default_skills", lambda **kwargs: 0)
    monkeypatch.setattr(
        loader, "discover_skills_with_diagnostics", lambda **kwargs: SkillDiscoveryResult({}, ())
    )

    class StartupWorkflow(WorkflowPlugin):
        name = "startup_workflow"

    workflows = WorkflowRegistry()
    workflows.register(StartupWorkflow)
    monkeypatch.setattr(workflows_registry, "build_workflow_registry", lambda **kw: workflows)
    monkeypatch.setattr(agents_registry, "build_agents_registry", lambda **kw: AgentsRegistry())
    monkeypatch.setattr(discovery, "discover_project_tools", lambda **kw: PluginToolSet())
    monkeypatch.setattr(discovery, "warn_conflicts", lambda tools: None)
    monkeypatch.setattr(plugin_loader, "discover_command_plugins", lambda **kw: CommandPluginSet())
    monkeypatch.setattr(layers, "GlobalMemoryLayer", lambda: layers.SessionMemoryLayer())
    return tmp_path


@pytest.fixture
async def processor(tmp_path: Path):
    state = AppState.create(
        settings=SystemSettings(
            event_log_path=str(tmp_path / "ev.jsonl"), snapshot_path=str(tmp_path / "snap.json")
        ),
        policy=SecurityPolicy(),
    )
    proc = EventProcessor(initial_state=state, persist=False)
    task = asyncio.create_task(proc.run())
    yield proc
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


class _Run:
    """One session: ``await`` its turns and issue ``/effort`` the way the TUI does."""

    def __init__(self, session, processor) -> None:
        self.session = session
        self.processor = processor
        self.console = Console(record=True, width=120)
        self.notes: list[str] = []
        self._fake_tui = SimpleNamespace(_ctx=session)

    def effort(self, args: str = "") -> str:
        ctx = CommandContext(
            text=f"/effort {args}".strip(),
            args=args,
            model="m",
            console=self.console,
            config=self.session.cfg,
            effort=self.session.effort,
            set_effort=lambda value: TUISession.set_effort(self._fake_tui, value),  # type: ignore[arg-type]
            transient_notify=lambda _severity, text: self.notes.append(text),
        )
        assert _cmd_effort(ctx) is True
        return self.console.export_text(clear=True) + "\n".join(self.notes)

    async def turn(self) -> str:
        """Run one top-level turn; return the ``reasoning_effort`` it sent ('' for none)."""
        mock = MockTransport()
        mock.queue_response(
            Completion(
                id="c",
                model="mock",
                content="ok",
                tool_calls=[],
                stop_reason="end_turn",
                usage=TokenUsage(input_tokens=1, output_tokens=1),
            )
        )
        app_state = TUIAppState.create()
        exec_cfg = self.session.cfg.execution
        await _run_agent_turn(
            "go",
            runner=AgentRunnerBase(transport=mock, signals=SignalBus()),
            processor=self.processor,
            session_memory=ShortTermMemory(max_tokens=exec_cfg.effective_usable_budget()),
            max_agent_turns=3,
            conv_store=app_state.conversation,
            app_state=app_state,
            exec_cfg=exec_cfg,
            skills=None,
            mention_cache=MagicMock(),
            extra_tools=[],
            mcp_registry=None,
            active_agent="auto",
            approval_svc=None,
            output_collector=[],
        )
        await self.processor.drain()
        options = mock.calls[0].request_options
        return "" if options is None else str(options.provider.get("reasoning_effort", ""))

    def close(self) -> None:
        self.session.session_log.close()
        self.session.session_memory.close()


async def _open(processor, effort: str | None = None) -> _Run:
    from agenthicc.runners.tui_session import _build_session_context

    session = await _build_session_context(
        None, [], headless=True, workflow_name="startup_workflow", effort=effort
    )
    return _Run(session, processor)


async def test_prd267_without_the_flag_the_session_value_saves_and_survives_a_restart(
    session_env: Path, processor
) -> None:
    home_config = session_env / "home" / ".agenthicc" / "agenthicc.toml"

    first = await _open(processor)
    try:
        assert await first.turn() == ""  # nothing set anywhere: no key is sent
        first.effort("low")
        assert await first.turn() == "low"  # the next turn carries it
        assert not home_config.exists()  # changing the session wrote nothing
        assert "Saved effort low (from session)" in first.effort("save")
    finally:
        first.close()
    assert home_config.read_text(encoding="utf-8") == '[execution]\neffort = "low"\n'

    restarted = await _open(processor)  # a new process, no flag
    try:
        assert "low (from config)" in restarted.effort()
        assert await restarted.turn() == "low"
    finally:
        restarted.close()


async def test_prd267_the_flag_wins_over_the_session_and_the_configuration(
    session_env: Path, processor
) -> None:
    home_config = session_env / "home" / ".agenthicc" / "agenthicc.toml"
    home_config.parent.mkdir(parents=True)
    home_config.write_text('[execution]\neffort = "medium"\n', encoding="utf-8")
    before = home_config.read_bytes()

    run = await _open(processor, effort="custom:Ultra")
    try:
        assert await run.turn() == "Ultra"  # the flag, forwarded verbatim, from the first turn
        said = run.effort("low")
        assert "--effort custom:Ultra wins until restart" in said
        assert await run.turn() == "Ultra"  # still the flag
        report = run.effort()
        assert "custom:Ultra (from --effort)" in report
        assert "--effort wins over the session value low until restart" in report
    finally:
        run.close()
    assert home_config.read_bytes() == before  # neither the flag nor /effort wrote the file


async def test_prd267_the_configuration_alone_is_sent_and_the_session_beats_it(
    session_env: Path, processor
) -> None:
    home_config = session_env / "home" / ".agenthicc" / "agenthicc.toml"
    home_config.parent.mkdir(parents=True)
    home_config.write_text('[execution]\neffort = "medium"\n', encoding="utf-8")

    run = await _open(processor)
    try:
        assert await run.turn() == "medium"
        run.effort("xhigh")
        assert await run.turn() == "xhigh"
    finally:
        run.close()
