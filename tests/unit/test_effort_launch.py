"""PRD-267: ``--effort`` from the command line to a session, a detached worker and its retries."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from lauren_ai._transport._mock import MockTransport

from agenthicc.background import BackgroundSession, BackgroundStore, BackgroundSupervisor
from agenthicc.background import LaunchSpec, SessionStatus
from agenthicc.background.supervisor import BackgroundRequest
from agenthicc.background.worker import WorkerRequest
from agenthicc.cli.context import CLIContext
from agenthicc.cli.parser import _fast_help_parser, parse_cli

pytestmark = pytest.mark.unit


# ── the flag ──────────────────────────────────────────────────────────────────


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Parse an argument vector from an empty project and home."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    def parse(*argv: str) -> CLIContext:
        monkeypatch.setattr(sys, "argv", ["agenthicc", *argv])
        return parse_cli()[0]

    return parse


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("high", "high"),
        ("max", "max"),
        ("HIGH", "high"),
        ("custom:ultra", "custom:ultra"),
        ("custom:Ultra.2", "custom:Ultra.2"),
    ],
)
def test_prd267_effort_flag_reaches_cli_context(cli, given: str, stored: str) -> None:
    assert cli("--effort", given, "config", "show").effort == stored


def test_prd267_no_flag_leaves_the_context_unset(cli) -> None:
    assert cli("config", "show").effort is None


@pytest.mark.parametrize("given", ["bogus", "custom:", "custom:a b", "custom:" + "x" * 65])
def test_prd267_a_bad_flag_value_exits_2_with_one_bounded_line(
    cli, capsys: pytest.CaptureFixture[str], given: str
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli("--effort", given, "config", "show")
    assert exit_info.value.code == 2
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert last.startswith("agenthicc: error: argument --effort: ")
    assert "Traceback" not in last and len(last) < 250


def test_prd267_a_control_character_is_never_echoed(
    cli, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli("--effort", "custom:a\x1b[31mb", "config", "show")
    assert "\x1b" not in capsys.readouterr().err


def test_prd267_the_flag_is_in_help_and_the_help_path_does_not_load_the_effort_module() -> None:
    assert "--effort" in _fast_help_parser().format_help()
    program = (
        "import sys; from agenthicc.cli.parser import _fast_help_parser;"
        "_fast_help_parser().format_help(); print('agenthicc.effort' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False"


# ── a detached session keeps the flag across resume and retry ─────────────────


def _supervisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackgroundSupervisor:
    supervisor = BackgroundSupervisor(
        BackgroundStore(tmp_path / "background"), artifact_root=tmp_path / "sessions"
    )
    supervisor.queue_enabled = False
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *args, **kwargs: SimpleNamespace(pid=4321, poll=lambda: None),
    )
    return supervisor


def _failed(supervisor: BackgroundSupervisor, tmp_path: Path, launch: LaunchSpec) -> str:
    session = supervisor.submit(intent="build it", cwd=str(tmp_path), launch=launch)
    supervisor.store.update(session.session_id, status=SessionStatus.FAILED, error="HTTP 500")
    return session.session_id


def _request(supervisor: BackgroundSupervisor, session_id: str) -> BackgroundRequest:
    return BackgroundRequest.from_mapping(
        json.loads(supervisor._request_path(session_id).read_text(encoding="utf-8"))
    )


def test_prd267_launchspec_roundtrip_preserves_effort() -> None:
    spec = LaunchSpec(set_overrides=("a=b",), effort="custom:ultra")
    assert LaunchSpec.from_mapping(spec.to_dict()) == spec


def test_prd267_a_launch_record_from_before_the_field_loads_with_an_empty_effort() -> None:
    legacy = {"config_path": None, "set_overrides": ["a=b"], "set_secret_overrides": []}
    assert LaunchSpec.from_mapping(legacy).effort == ""
    assert LaunchSpec().effort == ""
    assert LaunchSpec.from_mapping({"effort": 7}).effort == ""


def test_prd267_launch_spec_is_built_from_the_flag(cli) -> None:
    from agenthicc.cli.commands.background import _explicit_launch, _launch_from_flags

    with_flag = cli("--effort", "high", "config", "show")
    assert _launch_from_flags(with_flag).effort == "high"
    assert _explicit_launch(with_flag) == _launch_from_flags(with_flag)  # the flag is a launch flag

    without = cli("config", "show")
    assert _launch_from_flags(without).effort == ""
    assert _explicit_launch(without) is None  # nothing given: keep the recorded launch


def test_prd267_detached_resume_keeps_effort(tmp_path: Path, monkeypatch) -> None:
    supervisor = _supervisor(tmp_path, monkeypatch)
    session_id = _failed(supervisor, tmp_path, LaunchSpec(effort="high"))
    assert _request(supervisor, session_id).effort == "high"  # the first launch

    supervisor.resume(session_id)

    request = _request(supervisor, session_id)
    assert request.effort == "high"
    assert WorkerRequest.from_mapping(request.to_dict()).effort == "high"
    assert supervisor.recorded_launch(session_id).effort == "high"  # type: ignore[union-attr]


def test_prd267_detached_retry_keeps_effort(tmp_path: Path, monkeypatch) -> None:
    supervisor = _supervisor(tmp_path, monkeypatch)
    session_id = _failed(supervisor, tmp_path, LaunchSpec(effort="custom:ultra"))

    retried = supervisor.retry(session_id)

    assert retried.session_id != session_id
    assert _request(supervisor, retried.session_id).effort == "custom:ultra"


def test_prd267_an_explicit_launch_replaces_the_recorded_effort(
    tmp_path: Path, monkeypatch
) -> None:
    supervisor = _supervisor(tmp_path, monkeypatch)
    session_id = _failed(supervisor, tmp_path, LaunchSpec(effort="high"))

    supervisor.resume(session_id, launch=LaunchSpec(effort="low"))
    assert _request(supervisor, session_id).effort == "low"
    assert supervisor.recorded_launch(session_id).effort == "low"  # type: ignore[union-attr]


def test_prd267_a_session_from_before_launch_records_keeps_the_effort_of_its_last_request(
    tmp_path: Path, monkeypatch
) -> None:
    supervisor = _supervisor(tmp_path, monkeypatch)
    session_id = _failed(supervisor, tmp_path, LaunchSpec(effort="xhigh"))
    supervisor._launch_path(session_id).unlink()  # a session created before AGI-04

    assert supervisor.recorded_launch(session_id) == LaunchSpec(effort="xhigh")


def test_prd267_a_new_input_turn_keeps_the_saved_effort(tmp_path: Path, monkeypatch) -> None:
    supervisor = _supervisor(tmp_path, monkeypatch)
    session_id = _failed(supervisor, tmp_path, LaunchSpec(effort="max"))
    session: BackgroundSession = supervisor.store.get(session_id)

    assert supervisor._input_reactivation_request(session).effort == "max"


def test_prd267_a_damaged_effort_in_a_request_is_bounded(tmp_path: Path) -> None:
    mapping = {"session_id": "s", "intent": "i", "cwd": str(tmp_path), "effort": "x" * 5000}
    assert len(BackgroundRequest.from_mapping(mapping).effort) <= 80
    assert len(WorkerRequest.from_mapping(mapping).effort) <= 80
    assert BackgroundRequest.from_mapping({**mapping, "effort": 3}).effort == ""
    assert WorkerRequest.from_mapping({**mapping, "effort": ["x"]}).effort == ""


def test_prd267_a_detached_goal_run_carries_the_flag(tmp_path: Path) -> None:
    from agenthicc.runs.manager import GoalRunService
    from agenthicc.runs.store import RunStore

    launches: list[LaunchSpec] = []

    class _Supervisor:
        store = BackgroundStore(tmp_path / "background")

        def submit(self, **kwargs: object) -> BackgroundSession:
            launch = kwargs["launch"]
            assert isinstance(launch, LaunchSpec)
            launches.append(launch)
            return self.store.create(
                BackgroundSession.create(
                    str(kwargs["session_id"]),
                    title="goal",
                    cwd=str(kwargs["cwd"]),
                    workflow_name=str(kwargs["workflow_name"]),
                    intent=str(kwargs["intent"]),
                    run_id=str(kwargs.get("run_id", "")),
                    role="main",
                )
            )

    manager = GoalRunService(
        store=RunStore(tmp_path / "runs"), supervisor=_Supervisor(), require_git=False
    )
    manager._validate_workflow = lambda _name: None  # type: ignore[method-assign]

    manager.start_detached("Goal", repository=tmp_path, effort="high")
    manager.start_detached("Goal", repository=tmp_path)

    assert [launch.effort for launch in launches] == ["high", ""]


# ── the session applies the flag ──────────────────────────────────────────────


@pytest.fixture
def session_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The real session assembly boundary, without a network call (as in test_tui_session_coverage)."""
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
    monkeypatch.setattr(tui_session, "_SESSIONS_DIR", root)
    monkeypatch.setattr("agenthicc.tui.runtime.session_log._SESSIONS_DIR", root)
    monkeypatch.setattr("agenthicc.tui.runtime.session_log._SESSION_INDEX", root / "index.json")
    monkeypatch.setattr(memory_journal, "_SESSIONS_DIR", root)
    monkeypatch.setattr(
        "agenthicc.session_service.SessionService",
        lambda: SessionService(store_root=root / "service"),
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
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


async def _session(effort: str | None = None, **kwargs: object):
    from agenthicc.runners.tui_session import _build_session_context

    return await _build_session_context(
        None, [], headless=True, workflow_name="startup_workflow", effort=effort, **kwargs
    )


def _close(session) -> None:
    session.session_log.close()
    session.session_memory.close()


async def test_prd267_the_flag_beats_the_configuration(session_env: Path) -> None:
    (session_env / "agenthicc.toml").write_text('[execution]\neffort = "low"\n', encoding="utf-8")

    session = await _session("max")
    try:
        assert session.cfg.execution.effort == "max"
        assert (session.effort.flag, session.effort.config) == ("max", "low")
        assert session.effort.resolution().source == "--effort"
    finally:
        _close(session)


async def test_prd267_the_configuration_applies_without_a_flag(session_env: Path) -> None:
    (session_env / "agenthicc.toml").write_text(
        '[execution]\neffort = "MEDIUM"\n', encoding="utf-8"
    )

    session = await _session()
    try:
        assert session.cfg.execution.effort == "medium"
        assert session.effort.resolution().source == "config"
    finally:
        _close(session)


async def test_prd267_nothing_set_means_nothing_sent(session_env: Path) -> None:
    session = await _session()
    try:
        assert session.cfg.execution.effort == ""
        assert session.cfg.execution.turn_request_options(MockTransport()) is None
        assert session.effort.resolution().source == "none"
    finally:
        _close(session)


async def test_prd267_a_custom_flag_is_forwarded_verbatim(session_env: Path) -> None:
    session = await _session("custom:Ultra")
    try:
        options = session.cfg.execution.turn_request_options(MockTransport())
        assert options.provider == {"reasoning_effort": "Ultra"}  # type: ignore[union-attr]
    finally:
        _close(session)


async def test_prd267_the_shared_snapshot_is_not_changed_by_a_session(session_env: Path) -> None:
    """A later session handed the same snapshot must not inherit this session's effort."""
    from agenthicc.config import load_config

    (session_env / "agenthicc.toml").write_text('[execution]\neffort = "low"\n', encoding="utf-8")
    snapshot = load_config(project_path=session_env / "agenthicc.toml")

    session = await _session("max", config=snapshot)
    try:
        assert session.cfg.execution.effort == "max"
        assert session.cfg is not snapshot
        assert snapshot.execution.effort == "low"
    finally:
        _close(session)


async def test_prd267_a_damaged_flag_fails_the_session_with_one_bounded_line(
    session_env: Path,
) -> None:
    with pytest.raises(ValueError, match=r"^--effort: ") as caught:
        await _session("custom:a b")
    assert "\n" not in str(caught.value)


# ── the hosted terminal ───────────────────────────────────────────────────────


def test_prd267_the_hosted_terminal_wire_carries_the_flag() -> None:
    from agenthicc.runners.hosted_session import _cli_wire

    assert _cli_wire(CLIContext(effort="custom:Ultra"))["effort"] == "custom:Ultra"
    assert _cli_wire(CLIContext())["effort"] is None


async def test_prd267_a_hosted_live_handoff_carries_the_flag_not_the_session_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenthicc.cli.context import CLIFlags
    from agenthicc.effort import EffortState
    from agenthicc.runners.hosted_view import HostedView, _View

    monkeypatch.setattr("agenthicc.background.integration._last_user_text", lambda _s: "carry on")
    seen: list[LaunchSpec] = []

    class _Supervisor:
        def prepare_live_handoff(self, lease: object, record: object, **kwargs: object) -> None:
            launch = kwargs["launch"]
            assert isinstance(launch, LaunchSpec)
            seen.append(launch)
            raise OSError("stop after the launch is built")

        def reconcile_live_handoff(self, lease: object, **kwargs: object) -> None:
            return None  # nothing to reconcile: the OSError propagates and ends the detach

    ctx = SimpleNamespace(
        owner_lease=SimpleNamespace(path=tmp_path / "lease" / "owner"),
        session_id="hosted-session",
        config_path=None,
        cfg_overrides=("a=b",),
        cfg_secret_overrides=(),
        goal_run_id="",
        workflow_stack=SimpleNamespace(base_dispatch_name="goal_flow"),
        effort=EffortState(flag="max", session="low", config="medium"),
        app_state=SimpleNamespace(
            cli_flags=CLIFlags(),
            active_mode=lambda: SimpleNamespace(name="Safe"),
            conversation=SimpleNamespace(
                notify_transient=lambda _text: None,
                handoff_pending=SimpleNamespace(set=lambda _value: None),
            ),
        ),
    )
    session = SimpleNamespace(_ctx=ctx, _workflow_handle=None)
    view = HostedView(_Supervisor(), 80, 24)  # type: ignore[arg-type]

    await view._detach(session, _View(stream=None, generation=1))  # type: ignore[arg-type]

    assert [launch.effort for launch in seen] == ["max"]
    assert seen[0].set_overrides == ("a=b",)
