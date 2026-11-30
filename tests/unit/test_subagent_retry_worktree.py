"""SUBAGENT-24: a retried file-changing worker gets a fresh worktree, like its first attempt.

SUBAGENT-27: a continued worker is isolated by the same rule.
"""

from __future__ import annotations

import subprocess
from collections import defaultdict, deque
from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._transport import Completion, TokenUsage
from lauren_ai._transport._mock import MockTransport

from agenthicc.agent_tools import AGENT_TOOLS
from agenthicc.config import SubagentSettings
from agenthicc.subagents.pool import (
    SubagentAdmissionError,
    SubagentPool,
    SubagentTask,
    active_pool,
)
from agenthicc.tools.surface import ToolSurface
from agenthicc.tools.workspace_access import (
    WorkspaceAccessPolicy,
    WorkspaceScope,
    current_workspace_access,
)
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.runtime.mode_manager import build_default_registry

pytestmark = pytest.mark.unit


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True, timeout=30
    ).stdout.strip()


def _worktrees(repo: Path) -> list[str]:
    return [
        line.split(" ", 1)[1]
        for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
        if line.startswith("worktree ")
    ]


def _final(text: str) -> Completion:
    return Completion(
        id="final",
        model="mock-model",
        content=text,
        tool_calls=[],
        stop_reason="end_turn",
        usage=TokenUsage(input_tokens=1, output_tokens=1),
    )


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "shared.py").write_text("def a():\n    return 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


class _ByTask(MockTransport):
    """Answers each worker from its own script, chosen by the marker in its task.

    Workers interleave, so one shared queue would hand a worker its sibling's
    answer. Records, for every provider call, the workspace root the worker saw
    and which files its snapshot already held.
    """

    def __init__(self, scripts: dict[str, list[Completion]]) -> None:
        super().__init__()
        self.scripts = {marker: deque(items) for marker, items in scripts.items()}
        self.seen: dict[str, list[tuple[Path, frozenset[str]]]] = defaultdict(list)
        #: ``shared.py`` as each call's workspace held it.
        self.shared_text: dict[str, list[str]] = defaultdict(list)

    def add(self, marker: str, *items: Completion) -> None:
        self.scripts[marker].extend(items)

    async def complete(self, messages, **kwargs):  # type: ignore[no-untyped-def]
        text = str(messages[0])
        marker = next(name for name in self.scripts if name in text)
        policy = current_workspace_access()
        assert policy is not None
        root = policy.scope.primary_root
        self.seen[marker].append((root, frozenset(path.name for path in root.iterdir())))
        self.shared_text[marker].append((root / "shared.py").read_text())
        self._queue.append(self.scripts[marker].popleft())
        return await super().complete(messages, **kwargs)


def _tool_use(name: str, arguments: dict[str, str], use_id: str) -> Completion:
    scratch = MockTransport()
    scratch.queue_tool_use(name, arguments, tool_use_id=use_id)
    item = scratch._queue.popleft()
    assert isinstance(item, Completion)
    return item


def _write(path: str, content: str, use_id: str) -> Completion:
    return _tool_use("write_file", {"path": path, "content": content}, use_id)


def _pool(
    repo: Path, transport: MockTransport, markers: list[str], *, isolation: str = "auto"
) -> SubagentPool:
    state = AppState.create()
    state.active_mode.set(build_default_registry().get("Yolo"))
    policy = WorkspaceAccessPolicy(WorkspaceScope.create(repo), mode_provider=state.active_mode)
    return SubagentPool(
        [SubagentTask(marker, "implementer", f"{marker}: change a file") for marker in markers],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple(AGENT_TOOLS)),
        max_concurrent=4,
        app_state=state,
        workspace_access=policy,
        subagent_settings=SubagentSettings(isolation=isolation),  # type: ignore[arg-type]
        conversation_id="sess",
    )


async def test_a_retry_of_an_isolated_worker_runs_in_a_fresh_worktree_of_the_current_state(
    repo: Path,
) -> None:
    transport = _ByTask(
        {
            "ALPHA": [_write("alpha.py", "ALPHA\n", "a"), _final("Wrote alpha.py.")],
            "BETA": [_final("I will do it later.")],  # narrates: fails missing_mutation
        }
    )
    pool = _pool(repo, transport, ["ALPHA", "BETA"])
    first = await pool.run()
    assert first.succeeded == 1 and first.failed == 1
    assert (repo / "alpha.py").read_text() == "ALPHA\n"
    transport.add("BETA", _write("beta.py", "BETA\n", "b"), _final("Wrote beta.py."))

    retried = await pool.retry_worker("BETA")

    assert retried is not None and retried.ok is True
    (first_root, _), (retry_root, retry_files) = (
        transport.seen["BETA"][0],
        transport.seen["BETA"][-1],
    )
    assert repo not in {first_root, retry_root}  # neither attempt ran in the parent's workspace
    assert retry_root != first_root  # a new worktree, not the first attempt's
    assert "alpha.py" in retry_files  # cut from the parent's *current* state
    assert (repo / "beta.py").read_text() == "BETA\n"  # applied back like any worker
    assert retried.integration == "applied"
    assert _worktrees(repo) == [str(repo)]  # nothing left behind
    assert active_pool(pool.pool_id) is None


async def test_a_retry_after_a_kept_failed_attempt_leaves_that_attempt_untouched(
    repo: Path,
) -> None:
    clash = "def a():\n    return {}\n"
    transport = _ByTask(
        {
            "ALPHA": [_write("shared.py", clash.format("'A'"), "a"), _final("Edited shared.py.")],
            "BETA": [_write("shared.py", clash.format("'B'"), "b"), _final("Edited shared.py.")],
        }
    )
    pool = _pool(repo, transport, ["ALPHA", "BETA"])
    first = await pool.run()
    assert first.succeeded == 1 and first.failed == 1
    loser = next(worker for worker in ("ALPHA", "BETA") if pool._results[worker].error_code != "")
    failed = pool._results[loser]
    assert failed.error_code == "integration_conflict"
    kept = Path(failed.workspace)
    winner_text = (repo / "shared.py").read_text()
    transport.add(
        loser,
        _write("extra.py", "EXTRA\n", "c"),
        _final("Wrote extra.py instead."),
    )

    retried = await pool.retry_worker(loser)

    assert retried is not None and retried.ok is True
    retry_root, retry_files = transport.seen[loser][-1]
    assert retry_root != kept and repo not in {retry_root}
    # It starts from the parent's state, which holds the sibling's applied edit
    # and not the failed attempt's unapplied one.
    assert transport.shared_text[loser][-1] == winner_text
    assert "shared.py" in retry_files
    assert (repo / "shared.py").read_text() == winner_text
    # The failed attempt's branch and worktree are evidence: still there, still intact.
    assert str(kept) in _worktrees(repo)
    assert failed.branch in _git(repo, "branch", "--format=%(refname:short)").splitlines()
    assert pool.lifecycle(loser).previous_attempts[0].branch == failed.branch  # type: ignore[union-attr]
    assert len(_worktrees(repo)) == 2  # the repository and the kept attempt only


async def test_a_retry_of_a_shared_worker_stays_shared(repo: Path) -> None:
    transport = _ByTask({"ALPHA": [_final("Later.")]})
    pool = _pool(repo, transport, ["ALPHA"])  # auto + one worker: the first attempt ran shared
    first = await pool.run()
    assert first.failed == 1
    transport.add("ALPHA", _write("alpha.py", "A\n", "a"), _final("Wrote alpha.py."))

    retried = await pool.retry_worker("ALPHA")

    assert retried is not None and retried.ok is True
    assert {root for root, _ in transport.seen["ALPHA"]} == {repo}
    assert _worktrees(repo) == [str(repo)]


async def test_a_retry_in_worktree_mode_isolates_a_single_worker(repo: Path) -> None:
    transport = _ByTask({"ALPHA": [_final("Later.")]})
    pool = _pool(repo, transport, ["ALPHA"], isolation="worktree")
    await pool.run()
    transport.add("ALPHA", _write("alpha.py", "A\n", "a"), _final("Wrote alpha.py."))

    retried = await pool.retry_worker("ALPHA")

    assert retried is not None and retried.ok is True
    assert repo not in {root for root, _ in transport.seen["ALPHA"]}
    assert (repo / "alpha.py").read_text() == "A\n"


async def test_a_retry_that_cannot_get_its_worktree_is_refused_not_run_shared(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _ByTask({"ALPHA": [_final("Later.")], "BETA": [_final("Later.")]})
    pool = _pool(repo, transport, ["ALPHA", "BETA"])
    first = await pool.run()
    assert first.failed == 2
    calls = len(transport.calls)
    attempt = pool.lifecycle("BETA").attempt  # type: ignore[union-attr]
    monkeypatch.setattr("agenthicc.subagents.isolation.git_repository_for", lambda root: None)

    with pytest.raises(SubagentAdmissionError, match="the retry needs its own worktree"):
        await pool.retry_worker("BETA")

    assert len(transport.calls) == calls  # no worker ran in the shared workspace
    assert pool.lifecycle("BETA").attempt == attempt  # type: ignore[union-attr]
    assert active_pool(pool.pool_id) is None
    assert _worktrees(repo) == [str(repo)]


async def test_a_retry_worktree_is_prepared_from_the_project_like_the_first_attempt(
    repo: Path,
) -> None:
    (repo / ".gitignore").write_text(".env\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore .env")
    (repo / ".worktreeinclude").write_text(".env\n")
    (repo / ".env").write_text("TOKEN=abc\n")
    transport = _ByTask(
        {"ALPHA": [_write("alpha.py", "A\n", "a"), _final("Wrote.")], "BETA": [_final("Later.")]}
    )
    pool = _pool(repo, transport, ["ALPHA", "BETA"])
    await pool.run()
    transport.add("BETA", _write("beta.py", "B\n", "b"), _final("Wrote."))

    retried = await pool.retry_worker("BETA")

    assert retried is not None and retried.ok is True
    assert all(".env" in names for _, names in transport.seen["BETA"])  # both attempts


async def test_a_continued_isolated_worker_runs_in_a_fresh_worktree_of_the_current_state(
    repo: Path,
) -> None:
    transport = _ByTask(
        {
            "ALPHA": [_write("alpha.py", "ALPHA\n", "a"), _final("Wrote alpha.py.")],
            "BETA": [_write("beta.py", "BETA\n", "b"), _final("Wrote beta.py.")],
        }
    )
    pool = _pool(repo, transport, ["ALPHA", "BETA"])  # auto + two writers: both isolated
    first = await pool.run()
    assert first.succeeded == 2
    transport.add("ALPHA", _write("more.py", "MORE\n", "c"), _final("Wrote more.py."))

    continued = await pool.continue_worker("ALPHA", "now add more.py")

    assert continued is not None and continued.ok is True
    first_root, _ = transport.seen["ALPHA"][0]
    continue_root, continue_files = transport.seen["ALPHA"][-1]
    # A lone continuation in "auto" mode is not a pool of two, yet it still gets
    # a worktree, because its first attempt had one: never the parent's workspace.
    assert repo not in {first_root, continue_root}
    assert continue_root != first_root
    assert {"alpha.py", "beta.py"} <= continue_files  # cut from the parent's current state
    assert (repo / "more.py").read_text() == "MORE\n"
    assert continued.integration == "applied"
    assert _worktrees(repo) == [str(repo)]
    assert active_pool(pool.pool_id) is None


async def test_a_continued_shared_worker_stays_shared(repo: Path) -> None:
    transport = _ByTask({"ALPHA": [_write("alpha.py", "A\n", "a"), _final("Wrote alpha.py.")]})
    pool = _pool(repo, transport, ["ALPHA"])  # auto + one worker: the first attempt ran shared
    assert (await pool.run()).succeeded == 1
    transport.add("ALPHA", _write("more.py", "M\n", "b"), _final("Wrote more.py."))

    continued = await pool.continue_worker("ALPHA", "now add more.py")

    assert continued is not None and continued.ok is True
    assert {root for root, _ in transport.seen["ALPHA"]} == {repo}
    assert _worktrees(repo) == [str(repo)]


async def test_a_continuation_that_cannot_get_its_worktree_is_refused_not_run_shared(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = _ByTask(
        {
            "ALPHA": [_write("alpha.py", "A\n", "a"), _final("Wrote alpha.py.")],
            "BETA": [_write("beta.py", "B\n", "b"), _final("Wrote beta.py.")],
        }
    )
    pool = _pool(repo, transport, ["ALPHA", "BETA"])
    assert (await pool.run()).succeeded == 2
    calls = len(transport.calls)
    attempt = pool.lifecycle("BETA").attempt  # type: ignore[union-attr]
    monkeypatch.setattr("agenthicc.subagents.isolation.git_repository_for", lambda root: None)

    with pytest.raises(SubagentAdmissionError, match="the continuation needs its own worktree"):
        await pool.continue_worker("BETA", "again")

    assert len(transport.calls) == calls  # no worker ran in the shared workspace
    assert pool.lifecycle("BETA").attempt == attempt  # type: ignore[union-attr]
    assert active_pool(pool.pool_id) is None
    assert _worktrees(repo) == [str(repo)]
