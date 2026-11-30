"""SUBAGENT-25: pool worktrees receive the project's git-ignored files and trusted setup."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agenthicc.subagents import bootstrap
from agenthicc.subagents.isolation import IsolationError, PoolIsolation
from agenthicc.worktrees.environment import EnvironmentTrustStore, load_environment_manifest

pytestmark = pytest.mark.unit

needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="needs bubblewrap")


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


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Setup caches and trust live under ``~/.agenthicc``; keep them out of the real home."""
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
    (root / ".gitignore").write_text(".env\n*.local\nprivate/\nsecret.txt\nlink.env\n")
    (root / "app.py").write_text("print('app')\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    (root / ".env").write_text("TOKEN=abc\n")
    (root / ".env").chmod(0o600)
    (root / "secret.txt").write_text("not listed\n")
    (root / "config").mkdir()
    (root / "config" / "db.local").write_text("db=1\n")
    (root / "private").mkdir()
    (root / "private" / "key.pem").write_text("KEY\n")
    (root / "private" / "nested").mkdir()
    (root / "private" / "nested" / "deep.txt").write_text("deep\n")
    return root


def _include(repo: Path, *lines: str) -> None:
    (repo / ".worktreeinclude").write_text("\n".join(lines) + "\n")


def _isolation(repo: Path, tmp_path: Path, **options: object) -> PoolIsolation:
    return PoolIsolation(
        repo,
        session_id="sess",
        pool_id="poolpool",
        worktree_root=tmp_path / "wt",
        trust_store=EnvironmentTrustStore(tmp_path / "trust.json"),
        **options,  # type: ignore[arg-type]
    )


# ── copying listed, git-ignored files ────────────────────────────────────────


async def test_listed_ignored_files_are_copied_and_unlisted_ones_are_not(
    repo: Path, tmp_path: Path
) -> None:
    _include(repo, "# secrets the tests need", ".env", "config/*.local", "private/", "")
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0", "task-1"])

    for workspace in workspaces.values():
        assert set(workspace.included) == {
            ".env",
            "config/db.local",
            "private/key.pem",
            "private/nested/deep.txt",
        }
        assert (workspace.path / ".env").read_text() == "TOKEN=abc\n"
        assert (workspace.path / "private" / "nested" / "deep.txt").read_text() == "deep\n"
        assert not (workspace.path / "secret.txt").exists()  # ignored, but not listed
        assert os.stat(workspace.path / ".env").st_mode & 0o777 == 0o600  # a secret stays private
    await isolation.cleanup(frozenset())
    assert _worktrees(repo) == [str(repo)]  # the copies leave with the worktree


async def test_a_later_prepare_prepares_only_its_own_worktrees(repo: Path, tmp_path: Path) -> None:
    """A dependent's worktree is cut later (SUBAGENT-29) and prepared like the first ones."""
    _include(repo, ".env")
    isolation = _isolation(repo, tmp_path)

    first = await isolation.prepare(["impl"])
    (first["impl"].path / ".env").write_text("TOKEN=changed-by-the-worker\n")
    late = await isolation.prepare(["check"])

    assert late["check"].included == (".env",)
    assert (late["check"].path / ".env").read_text() == "TOKEN=abc\n"
    assert (first["impl"].path / ".env").read_text() == "TOKEN=changed-by-the-worker\n"
    await isolation.cleanup(frozenset())


@needs_bwrap
async def test_a_later_prepare_runs_setup_in_the_new_worktree_only(
    repo: Path, tmp_path: Path
) -> None:
    counted = _MANIFEST.replace("echo installed > built.txt", "echo run >> setup-runs.txt")
    _manifest(repo, counted)
    _trust(tmp_path, repo)
    isolation = _isolation(repo, tmp_path)

    first = await isolation.prepare(["impl"])
    late = await isolation.prepare(["check"])

    assert (first["impl"].path / "setup-runs.txt").read_text() == "run\n"
    assert (late["check"].path / "setup-runs.txt").read_text() == "run\n"
    assert late["check"].setup_ran is True
    await isolation.cleanup(frozenset())


@needs_bwrap
async def test_a_failing_later_setup_removes_only_the_worktrees_that_call_made(
    repo: Path, tmp_path: Path
) -> None:
    _manifest(repo)
    _trust(tmp_path, repo)
    isolation = _isolation(repo, tmp_path)
    first = await isolation.prepare(["impl"])
    (repo / ".agenthicc" / "environment.toml").write_text(
        _MANIFEST.replace("echo installed > built.txt", "exit 3")
    )
    _git(repo, "add", "-f", ".agenthicc/environment.toml")
    _git(repo, "commit", "-q", "-m", "break setup")
    _trust(tmp_path, repo)

    with pytest.raises(IsolationError, match="failed"):
        await isolation.prepare(["check"])

    assert _worktrees(repo) == [str(repo), str(first["impl"].root)]
    await isolation.cleanup(frozenset())


async def test_a_copied_file_is_never_harvested_or_applied_back(repo: Path, tmp_path: Path) -> None:
    _include(repo, ".env")
    isolation = _isolation(repo, tmp_path)
    workspaces = await isolation.prepare(["task-0"])
    workspace = workspaces["task-0"]
    (workspace.path / ".env").write_text("TOKEN=changed-by-worker\n")
    (workspace.path / "new.py").write_text("NEW\n")

    harvest = await isolation.harvest("task-0")
    results = await isolation.integrate([("task-0", True)])
    await isolation.cleanup(frozenset())

    assert harvest.changed_paths == ("new.py",)
    assert results["task-0"].state == "applied"
    assert (repo / ".env").read_text() == "TOKEN=abc\n"  # the parent's own is untouched


async def test_a_file_that_is_listed_but_not_ignored_is_left_to_git(
    repo: Path, tmp_path: Path
) -> None:
    _include(repo, "app.py", "nothing-matches.txt")
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0"])
    checked_out = (workspaces["task-0"].path / "app.py").read_text()
    await isolation.cleanup(frozenset())

    assert workspaces["task-0"].included == ()
    assert checked_out == "print('app')\n"  # tracked: git checked it out, not the copier


async def test_a_listed_symlink_is_skipped_not_followed(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside the repository\n")
    (repo / "link.env").symlink_to(outside)
    _include(repo, "link.env", ".env")
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0"])
    await isolation.cleanup(frozenset())

    assert workspaces["task-0"].included == (".env",)
    assert not (workspaces["task-0"].path / "link.env").exists()


@pytest.mark.parametrize(
    "pattern",
    [
        "../outside",
        "a/../../outside",
        "/etc/passwd",
        ":(top).env",
        "!.env",
        "~/.ssh/id_rsa",
        ".git/config",
        "sub/.git/config",
        "back\\slash",
    ],
)
async def test_a_pattern_that_could_leave_the_repository_refuses_the_pool(
    repo: Path, tmp_path: Path, pattern: str
) -> None:
    _include(repo, ".env", pattern)
    isolation = _isolation(repo, tmp_path)

    with pytest.raises(IsolationError, match="worktreeinclude line 2"):
        await isolation.prepare(["task-0"])

    assert _worktrees(repo) == [str(repo)]


async def test_a_list_that_matches_too_much_is_refused_not_copied_partially(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _include(repo, "private/")
    monkeypatch.setattr(bootstrap, "MAX_INCLUDED_FILES", 1)

    with pytest.raises(IsolationError, match="matches more than 1 files"):
        await _isolation(repo, tmp_path).prepare(["task-0"])
    assert _worktrees(repo) == [str(repo)]

    monkeypatch.setattr(bootstrap, "MAX_INCLUDED_FILES", 256)
    monkeypatch.setattr(bootstrap, "MAX_INCLUDED_FILE_BYTES", 3)
    with pytest.raises(IsolationError, match="is larger than 3 bytes"):
        await _isolation(repo, tmp_path).prepare(["task-0"])
    assert _worktrees(repo) == [str(repo)]


async def test_bootstrap_off_leaves_a_bare_worktree_and_ignores_the_list(
    repo: Path, tmp_path: Path
) -> None:
    _include(repo, ".env", "../outside")  # invalid, but never read
    isolation = _isolation(repo, tmp_path, bootstrap=False)

    workspaces = await isolation.prepare(["task-0"])
    await isolation.cleanup(frozenset())

    assert workspaces["task-0"].included == ()
    assert not (workspaces["task-0"].path / ".env").exists()


# ── trusted setup ─────────────────────────────────────────────────────────────

_MANIFEST = """\
version = 1

[[setup]]
id = "install"
command = "echo installed > built.txt && mkdir -p deps && echo lib > deps/lib.txt"
network = "none_declared"
"""


def _manifest(repo: Path, text: str = _MANIFEST, *, commit: bool = True) -> None:
    (repo / ".agenthicc").mkdir(exist_ok=True)
    (repo / ".agenthicc" / "environment.toml").write_text(text)
    if commit:
        _git(repo, "add", "-f", ".agenthicc/environment.toml")
        _git(repo, "commit", "-q", "-m", "manifest")


def _trust(tmp_path: Path, repo: Path) -> None:
    manifest = load_environment_manifest(repo)
    assert manifest is not None
    EnvironmentTrustStore(tmp_path / "trust.json").trust(manifest)


@needs_bwrap
async def test_trusted_setup_runs_in_every_worktree_and_is_not_the_workers_work(
    repo: Path, tmp_path: Path
) -> None:
    _manifest(repo)
    _trust(tmp_path, repo)
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0", "task-1"])
    for workspace in workspaces.values():
        assert workspace.setup_ran is True
        assert (workspace.path / "built.txt").read_text() == "installed\n"
        assert (workspace.path / "deps" / "lib.txt").exists()
    (workspaces["task-0"].path / "worker.py").write_text("W\n")
    harvest = await isolation.harvest("task-0")
    results = await isolation.integrate([("task-0", True)])
    await isolation.cleanup(frozenset())

    assert harvest.changed_paths == ("worker.py",)  # setup output is the base, not a change
    assert results["task-0"].state == "applied"
    assert not (repo / "built.txt").exists()  # nothing setup made reached the parent
    assert isolation.notes == ()


@needs_bwrap
async def test_an_untrusted_manifest_is_not_run_and_the_parent_is_told(
    repo: Path, tmp_path: Path
) -> None:
    _manifest(repo)
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0"])
    await isolation.cleanup(frozenset())

    assert workspaces["task-0"].setup_ran is False
    assert not (workspaces["task-0"].path / "built.txt").exists()
    assert len(isolation.notes) == 1
    assert "not trusted" in isolation.notes[0]
    assert "agenthicc worktrees trust . --confirm" in isolation.notes[0]


@needs_bwrap
async def test_a_manifest_edited_after_it_was_trusted_is_untrusted_again(
    repo: Path, tmp_path: Path
) -> None:
    _manifest(repo)
    _trust(tmp_path, repo)
    _manifest(repo, _MANIFEST.replace("echo installed", "echo tampered"), commit=False)
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0"])
    await isolation.cleanup(frozenset())

    assert workspaces["task-0"].setup_ran is False
    assert "not trusted" in isolation.notes[0]


@needs_bwrap
async def test_a_failing_setup_refuses_the_pool_and_leaves_nothing_behind(
    repo: Path, tmp_path: Path
) -> None:
    _manifest(repo, _MANIFEST.replace("echo installed > built.txt", "echo boom >&2; exit 3"))
    _trust(tmp_path, repo)
    isolation = _isolation(repo, tmp_path)

    with pytest.raises(IsolationError, match=r"step 'install' failed.*boom"):
        await isolation.prepare(["task-0", "task-1"])

    assert _worktrees(repo) == [str(repo)]
    assert _git(repo, "branch", "--format=%(refname:short)").splitlines() == ["main"]


async def test_setup_fails_closed_without_bubblewrap(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _manifest(repo)
    _trust(tmp_path, repo)
    monkeypatch.setattr("agenthicc.worktrees.environment.shutil.which", lambda name: None)
    isolation = _isolation(repo, tmp_path)

    with pytest.raises(IsolationError, match="sandbox_unavailable"):
        await isolation.prepare(["task-0"])

    assert _worktrees(repo) == [str(repo)]


async def test_an_invalid_manifest_is_reported_not_ignored(repo: Path, tmp_path: Path) -> None:
    _manifest(repo, "version = 2\n")
    isolation = _isolation(repo, tmp_path)

    with pytest.raises(IsolationError, match=r"invalid \.agenthicc/environment\.toml"):
        await isolation.prepare(["task-0"])

    assert _worktrees(repo) == [str(repo)]


@needs_bwrap
async def test_a_manifest_the_project_git_ignores_is_still_run_from_the_reviewed_copy(
    repo: Path, tmp_path: Path
) -> None:
    (repo / ".gitignore").write_text(".agenthicc/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore .agenthicc")
    _manifest(repo, commit=False)
    _trust(tmp_path, repo)
    isolation = _isolation(repo, tmp_path)

    workspaces = await isolation.prepare(["task-0"])
    built = (workspaces["task-0"].path / "built.txt").exists()
    await isolation.cleanup(frozenset())

    assert workspaces["task-0"].setup_ran is True
    assert built


@needs_bwrap
async def test_setup_sees_the_copied_files_and_cancelling_prepare_removes_the_worktrees(
    repo: Path, tmp_path: Path
) -> None:
    _include(repo, ".env")
    slow = _MANIFEST.replace(
        "echo installed > built.txt", "test -f .env && touch started.txt && sleep 60"
    )
    _manifest(repo, slow)
    _trust(tmp_path, repo)
    isolation = _isolation(repo, tmp_path)

    preparing = asyncio.create_task(isolation.prepare(["task-0"]))
    for _ in range(200):
        if any(Path(path, "started.txt").exists() for path in _worktrees(repo)[1:]):
            break
        await asyncio.sleep(0.05)
    else:
        preparing.cancel()
        pytest.fail("setup did not start, or could not see the copied .env")
    preparing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await preparing

    assert _worktrees(repo) == [str(repo)]
