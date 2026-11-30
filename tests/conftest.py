"""Shared fixtures for the agenthicc test suite (PRD-08)."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agenthicc.plugins.trust import ExtensionTrust, override_extension_trust

from agenthicc.kernel import (
    AppState,
    Event,
    EventProcessor,
    SecurityPolicy,
    SystemSettings,
    root_reducer,
)


@pytest.fixture
def untrusted_project(tmp_path: Path) -> Iterator[Path]:
    """A project whose exact authored bytes need an explicit trust record."""
    project = tmp_path / "project"
    project.mkdir()
    trust = ExtensionTrust(store_path=tmp_path / "trust.json", trusted_roots=())
    with override_extension_trust(trust):
        yield project


# ── git environment: never inherited from a hook ───────────────────────────────

# A git hook (the pre-push suite) runs with GIT_DIR and related variables set
# for the repository being pushed, as an absolute path from a linked worktree.
# Tests drive git against temporary repositories with ``git -C <tmp>``, and an
# inherited GIT_DIR silently redirects those commands to this repository:
# ``git init`` re-initialises it as bare, ``git config`` writes test identities
# into its config, and ``git add`` replaces its index. No test inherits them.
for _git_variable in (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
):
    os.environ.pop(_git_variable, None)


# ── terminal environment: the suite always runs on a capable terminal ──────

# Rich reads TERM when a Console is built: ``dumb`` (and an unset TERM in some
# images) marks the terminal as one that must receive no cursor controls, so
# ``LiveRegion.interactive`` is False and a frame writes nothing at all. Tests
# build consoles with ``force_terminal=True`` and then assert on the frames they
# receive, so a hook, an IDE, a container or a CI image that exports TERM=dumb
# would fail dozens of them with empty output rather than with a bug. The TUI
# tests model a capable terminal; nothing here exercises the dumb one (that path
# takes an explicit ``env=`` mapping, as in ``test_theme.py``).
if os.environ.get("TERM", "").strip().lower() in {"", "dumb", "unknown"}:
    os.environ["TERM"] = "xterm-256color"


# ── coverage: never combine an empty data file ─────────────────────────────────


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtestloop(session: pytest.Session) -> Iterator[None]:
    """Delete empty ``.coverage.*`` files before pytest-cov combines them.

    Under ``nox -s coverage`` (``patch = ["subprocess"]``) a child process
    that is forked or killed before coverage saves leaves a zero-byte data
    file behind, and the final combine then aborts the whole session with
    ``no such table: coverage_schema`` after every test has run. An empty
    file holds no measurements, so removing it loses nothing. This wrapper
    is innermost (``trylast``), so its teardown runs before pytest-cov's.
    """
    yield
    root = Path(str(session.config.rootpath))
    for data_file in root.glob(".coverage.*"):
        try:
            if data_file.stat().st_size == 0:
                data_file.unlink()
        except OSError:
            continue


# ── cassette mark: skipped unless the file is explicitly targeted ─────────────

_CASSETTE_FILE = Path(__file__).parent / "integration" / "test_cassette_replay.py"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "cassette: slow cassette-replay regression tests. Skipped by default; "
        "run with: pytest tests/integration/test_cassette_replay.py  or  --run-cassette",
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-cassette",
        action="store_true",
        default=False,
        help="Include cassette-replay regression tests (skipped by default).",
    )


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    if config.getoption("--run-cassette", default=False):
        return

    # Run if the cassette file (or a parent dir containing it) was given explicitly.
    explicitly_targeted = any(
        _CASSETTE_FILE.resolve() == Path(arg).resolve()
        or (Path(arg).is_dir() and _CASSETTE_FILE.is_relative_to(Path(arg).resolve()))
        for arg in config.args
        if Path(arg).exists()
    )
    if explicitly_targeted:
        return

    skip = pytest.mark.skip(
        reason=(
            "cassette-replay tests are skipped by default (slow). "
            "Run them with:  pytest tests/integration/test_cassette_replay.py  "
            "or add --run-cassette to any pytest invocation."
        )
    )
    for item in items:
        if item.get_closest_marker("cassette"):
            item.add_marker(skip)


@pytest.fixture
def tmp_settings(tmp_path) -> SystemSettings:
    return SystemSettings(
        event_log_path=str(tmp_path / ".agenthicc" / "events.jsonl"),
        snapshot_path=str(tmp_path / ".agenthicc" / "snapshot.json"),
        max_parallel_tasks=5,
        snapshot_every_n_events=1000,
    )


@pytest.fixture
def fresh_appstate(tmp_settings) -> AppState:
    return AppState.create(settings=tmp_settings, policy=SecurityPolicy())


class EventBusTestHarness:
    """Wraps EventProcessor, capturing all events for assertion."""

    def __init__(self, initial_state: AppState) -> None:
        self.captured: list[Event] = []
        self.processor = EventProcessor(
            initial_state=initial_state,
            reducer=self._capturing_reducer,
            persist=False,
        )

    def _capturing_reducer(self, state: AppState, event: Event):
        self.captured.append(event)
        return root_reducer(state, event)

    def events_of_type(self, event_type: str) -> list[Event]:
        return [e for e in self.captured if e.event_type == event_type]

    async def wait_for_event(self, event_type: str, timeout: float = 2.0) -> Event:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            matches = self.events_of_type(event_type)
            if matches:
                return matches[-1]
            await asyncio.sleep(0.005)
        raise TimeoutError(f"Event {event_type!r} not seen within {timeout}s")


@pytest.fixture
async def harness(fresh_appstate):
    h = EventBusTestHarness(fresh_appstate)
    task = asyncio.create_task(h.processor.run())
    yield h
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
async def running_processor(fresh_appstate):
    processor = EventProcessor(initial_state=fresh_appstate, persist=False)
    task = asyncio.create_task(processor.run())
    yield processor
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def make_mock_transport(responses: list[Any]):
    """Build a lauren-ai MockTransport pre-loaded with completions.

    Each entry is either a plain string (end_turn text response) or a dict
    {"tool_calls": [{"name": ..., "input": {...}}], "content": "..."} which
    becomes a tool_use completion.
    """
    from lauren_ai._transport import Completion, TokenUsage, ToolCall
    from lauren_ai._transport._mock import MockTransport

    mock = MockTransport()
    for i, response in enumerate(responses):
        if isinstance(response, dict) and "tool_calls" in response:
            tool_calls = [
                ToolCall(tool_use_id=f"tc-{i}-{j}", name=tc["name"], input=tc["input"])
                for j, tc in enumerate(response["tool_calls"])
            ]
            mock.queue_response(
                Completion(
                    id=f"mock-{i}",
                    model="mock",
                    content=response.get("content", ""),
                    tool_calls=tool_calls,
                    stop_reason="tool_use",
                    usage=TokenUsage(input_tokens=10, output_tokens=10),
                )
            )
        else:
            mock.queue_response(
                Completion(
                    id=f"mock-{i}",
                    model="mock",
                    content=str(response),
                    tool_calls=[],
                    stop_reason="end_turn",
                    usage=TokenUsage(input_tokens=10, output_tokens=10),
                )
            )
    return mock


@pytest.fixture
def mock_transport_factory():
    return make_mock_transport


@pytest.fixture(autouse=True)
def _trust_test_extensions(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[ExtensionTrust]:
    """Trust extension files tests create under pytest's temporary directories.

    Production trusts only ``~/.agenthicc`` by location; everything else needs
    a digest-bound record. Tests write plugin fixtures into temporary
    directories, so the suite's policy adds the pytest base temp directory as
    a trusted root and keeps its records in a temporary store. Tests that
    exercise trust itself install their own policy with
    ``override_extension_trust``.
    """
    base = tmp_path_factory.getbasetemp()
    trust = ExtensionTrust(
        store_path=base / "extension-trust.json",
        trusted_roots=(Path.home() / ".agenthicc", base),
    )
    with override_extension_trust(trust):
        yield trust


def _clear_rich_style_caches() -> None:
    """Drop the ``Style`` objects Rich shares between consoles."""
    from rich.style import Style

    Style.parse.cache_clear()
    Style.normalize.cache_clear()
    Style._add.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_rich_style_cache() -> Iterator[None]:
    """Keep one test's terminal colour depth out of the next test's output.

    Rich caches a style's ANSI codes on the ``Style`` object, whichever colour
    system first rendered it, and ``Style.parse`` and ``Style.__add__`` hand out
    shared instances. A test that renders a hex palette token to a 16-colour
    console would otherwise make a later truecolor console print 16-colour codes
    for the same token. A process has one terminal in production, so only tests
    need this.
    """
    _clear_rich_style_caches()
    yield
    _clear_rich_style_caches()


@pytest.fixture(autouse=True)
def _restore_active_theme() -> Iterator[None]:
    """Give every test the theme it started with.

    ``use_theme`` swaps a process-wide theme. A test that starts a real TUI
    session installs the one resolved from its (non-terminal) environment, and
    without this the next test would render in that theme.
    """
    from agenthicc.tui.theme import current_theme, use_theme

    before = current_theme()
    try:
        yield
    finally:
        if current_theme() is not before:
            use_theme(before)


@pytest.fixture(autouse=True)
def _isolate_user_state(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep ``~/.agenthicc/state.json`` (TUX-03) out of the developer's home.

    A test that starts a session reads and rewrites it (first run, upgrade,
    tip rotation), so every test gets a file of its own.
    """
    path = tmp_path_factory.mktemp("user-state") / "state.json"
    monkeypatch.setattr("agenthicc.user_state.state_path", lambda: path)


@pytest.fixture(scope="session")
def _signed_out_account_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A token-store directory whose cached account tier is a fresh ``signed_out``."""
    from agenthicc.auth import TokenStore

    directory = tmp_path_factory.mktemp("account")
    store = TokenStore()
    store._fallback_path = directory / "tokens.json"
    store._remember_tier("signed_out")
    return directory


@pytest.fixture(autouse=True)
def _isolate_keybindings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point the key-bindings and hub state files away from the developer's home."""
    monkeypatch.setenv(
        "AGENTHICC_KEYBINDINGS", str(tmp_path_factory.mktemp("keys") / "keybindings.toml")
    )
    # The agents hub's remembered sort, grouping and seen marks (AGX-06).
    monkeypatch.setenv(
        "AGENTHICC_AGENTS_HUB_STATE", str(tmp_path_factory.mktemp("hub") / "agents-hub.json")
    )
    # How often each command ran, which ranks the pickers (TUX-05).
    monkeypatch.setenv(
        "AGENTHICC_COMMAND_USAGE", str(tmp_path_factory.mktemp("usage") / "command-usage.json")
    )


@pytest.fixture(autouse=True)
def _tests_never_write_the_real_home(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A unit, integration or e2e test's ``~`` is a scratch directory, never the developer's.

    An unexpected turn failure appends its traceback to ``~/.agenthicc/logs/<session>.log``
    (the log the failure message points at), so any unit test that drives a failing turn with a
    session id would otherwise leave a file in the real home. Setting ``HOME`` keeps the hint
    text (``~/.agenthicc/logs/...``) the tests assert on. A test that needs its own home sets
    ``HOME`` itself, which overrides this one. Retry lines and swallowed-failure records go to
    the same log, so the integration and e2e suites, which drive agent turns, are covered too.
    """
    if not {"unit", "integration", "e2e"} & set(request.node.path.parts):
        return
    home = str(tmp_path_factory.mktemp("home"))
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)


@pytest.fixture(autouse=True)
def _isolate_account_tokens(_signed_out_account_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the token store away from the developer's keyring and home directory.

    In-process TUI sessions check the account tier after their first frame
    (AGX-02). Here that check answers ``signed_out`` from a temporary cache, so
    a test never reads real tokens or leaves a cached tier behind. Tests of the
    token store point ``_fallback_path`` at their own directory.
    """
    from agenthicc.auth import TokenStore

    original = TokenStore.__init__

    def isolated(self: TokenStore) -> None:
        original(self)
        self._fallback_path = _signed_out_account_dir / "tokens.json"

    monkeypatch.setattr(TokenStore, "__init__", isolated)
