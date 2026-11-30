"""Safe Git worktree lifecycle primitives.

This module is intentionally synchronous and side-effect explicit.  The
orchestrator may call it from an async session through ``asyncio.to_thread``;
keeping Git operations here makes the invariants easy to test with a real
temporary repository and prevents agent tools from receiving arbitrary Git
filesystem powers.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from dataclasses import dataclass
from pathlib import Path

from .model import WorktreeRecord, WorktreeStatus, WorkerResult


class WorktreeError(RuntimeError):
    """Base class for safe worktree operation failures."""


class RepositoryError(WorktreeError):
    """The target is not a usable Git repository."""


class WorktreeDirtyError(WorktreeError):
    """An operation would risk losing uncommitted changes."""


class WorktreeConflictError(WorktreeError):
    """A merge or rebase produced conflicts; the worker is preserved."""


class WorktreeNotFound(WorktreeError):
    """A requested worktree record or path does not exist."""


@dataclass(frozen=True)
class IntegrationResult:
    """Outcome of integrating a worker branch into the coordinator branch."""

    ok: bool
    repository: str
    branch: str
    head_commit: str = ""
    conflict_paths: tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True)
class WorktreeInspection:
    """Machine-derived state used for review and completion evidence."""

    record: WorktreeRecord
    result: WorkerResult
    diff: str = ""


@dataclass(frozen=True)
class PatchResult:
    """Outcome of applying a worker's patch to the repository's working tree."""

    ok: bool
    conflict_paths: tuple[str, ...] = ()
    message: str = ""


#: The identity git records on commits agenthicc makes for a subagent pool.
_AGENT_IDENTITY: dict[str, str] = {
    "GIT_AUTHOR_NAME": "agenthicc",
    "GIT_AUTHOR_EMAIL": "agenthicc@localhost",
    "GIT_COMMITTER_NAME": "agenthicc",
    "GIT_COMMITTER_EMAIL": "agenthicc@localhost",
}

_APPLY_FAILED = re.compile(r"^error: patch failed: (?P<path>.+?):\d+$")
_APPLY_REJECTED = re.compile(
    r"^error: (?P<path>.+?): (?:patch does not apply|already exists in working directory|"
    r"No such file or directory)$"
)

_SAFE_PART = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(value: str, fallback: str) -> str:
    cleaned = _SAFE_PART.sub("-", value.strip()).strip("-.")
    return (cleaned or fallback)[:48]


class WorktreeManager:
    """Create, inspect, integrate, recover, and safely remove worktrees."""

    def __init__(self, repository: Path | str, *, root: Path | str | None = None) -> None:
        self.repository = self._resolve_repository(Path(repository).expanduser())
        if root is None:
            root = Path.home() / ".agenthicc" / "worktrees" / self.repository.name
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _resolve_repository(path: Path) -> Path:
        try:
            raw = subprocess.run(
                ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise RepositoryError(f"not a Git repository: {path}") from exc
        if not raw:
            raise RepositoryError(f"Git returned no repository root for {path}")
        return Path(raw).resolve()

    def _run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        check: bool = True,
        env: Mapping[str, str] | None = None,
    ) -> str:
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=str(cwd or self.repository),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env=None if env is None else {**os.environ, **env},
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeError(f"Git command failed to start: {exc}") from exc
        output = (result.stdout + result.stderr).strip()
        if check and result.returncode != 0:
            raise WorktreeError(f"git {' '.join(args)} failed: {output[:1000]}")
        return output

    def head(self, *, cwd: Path | None = None) -> str:
        return self._run(["rev-parse", "HEAD"], cwd=cwd).splitlines()[0].strip()

    def branch(self, *, cwd: Path | None = None) -> str:
        return self._run(["symbolic-ref", "--short", "HEAD"], cwd=cwd).splitlines()[0].strip()

    def is_clean(self, *, cwd: Path | None = None) -> bool:
        output = self._run(["status", "--porcelain"], cwd=cwd, check=True)
        if not output:
            return True
        if (cwd or self.repository).resolve() != self.repository:
            return False
        # A project-local configured worktree root is infrastructure owned by
        # this manager. Ignore only that exact subtree; unrelated untracked
        # files still make the coordinator refuse to start.
        remaining: list[str] = []
        try:
            ignored_root = self.root.relative_to(self.repository).as_posix().rstrip("/") + "/"
        except ValueError:
            ignored_root = ""
        for line in output.splitlines():
            changed_path = line[3:].strip() if len(line) >= 4 else ""
            if ignored_root and (
                changed_path == ignored_root[:-1] or changed_path.startswith(ignored_root)
            ):
                continue
            remaining.append(line)
        return not remaining

    def ensure_clean(self, *, cwd: Path | None = None) -> None:
        if not self.is_clean(cwd=cwd):
            raise WorktreeDirtyError(f"Git worktree is dirty: {cwd or self.repository}")

    def validate_base(self, base_commit: str) -> str:
        if not base_commit or not re.fullmatch(r"[0-9a-fA-F]{7,64}", base_commit):
            raise WorktreeError("base_commit must be a Git object id")
        resolved = self._run(["rev-parse", f"{base_commit}^{{commit}}"]).splitlines()[0]
        return resolved

    def create(
        self,
        *,
        parent_session_id: str,
        task_id: str,
        base_commit: str | None = None,
        worktree_id: str | None = None,
        branch_name: str | None = None,
        require_clean: bool = True,
    ) -> WorktreeRecord:
        """Create one branch/worktree from an immutable repository base.

        *require_clean* (default) refuses a dirty repository, which the durable
        coordinator relies on. A caller whose base is a snapshot of the working
        state rather than ``HEAD`` (:meth:`snapshot_commit`) passes ``False``.
        """

        base = self.validate_base(base_commit or self.head())
        stable_id = worktree_id or uuid.uuid4().hex[:16]
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", stable_id):
            raise WorktreeError("worktree_id contains unsupported characters")
        branch = branch_name or (
            f"agenthicc/{_slug(parent_session_id, 'session')}/"
            f"{_slug(task_id, 'task')}-{stable_id[:8]}"
        )
        try:
            checked_branch = subprocess.run(
                ["git", "check-ref-format", "--branch", branch],
                cwd=str(self.repository),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeError("unable to validate Git branch name") from exc
        if checked_branch.returncode != 0:
            raise WorktreeError("branch_name is not a valid Git branch")
        path = (self.root / stable_id).resolve()
        if path.exists():
            # Deterministic callers (scheduled occurrences) may be recovering
            # a crash after Git created the worktree but before its receipt was
            # committed. Re-adopt only when both path and branch match exactly.
            try:
                actual_root = Path(
                    subprocess.run(
                        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=True,
                    ).stdout.strip()
                ).resolve()
                actual_branch = self.branch(cwd=path)
            except (OSError, subprocess.SubprocessError, WorktreeError) as exc:
                raise WorktreeError(f"existing worktree path is not recoverable: {path}") from exc
            if actual_root != path or actual_branch != branch:
                raise WorktreeError(
                    f"existing worktree does not match its recovery identity: {path}"
                )
            existing_head = self.head(cwd=path)
            existing_clean = self.is_clean(cwd=path)
            return WorktreeRecord(
                worktree_id=stable_id,
                repository=str(self.repository),
                path=str(path),
                branch=branch,
                base_commit=base,
                owner_session_id=parent_session_id,
                task_id=task_id,
                status=WorktreeStatus.ACTIVE,
                head_commit=existing_head,
                dirty=not existing_clean,
            )
        record = WorktreeRecord(
            worktree_id=stable_id,
            repository=str(self.repository),
            path=str(path),
            branch=branch,
            base_commit=base,
            owner_session_id=parent_session_id,
            task_id=task_id,
        )
        try:
            if require_clean:
                self.ensure_clean()
            try:
                branch_check = subprocess.run(
                    ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
                    cwd=str(self.repository),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise WorktreeError("unable to inspect worker branch") from exc
            branch_exists = branch_check.returncode == 0
            if branch_exists:
                branch_head = self._run(["rev-parse", f"refs/heads/{branch}^{{commit}}"])
                if branch_head != base:
                    raise WorktreeError("recovery branch exists at a different commit")
                self._run(["worktree", "add", str(path), branch])
            else:
                self._run(["worktree", "add", "-b", branch, str(path), base])
            actual_head = self.head(cwd=path)
            return record.evolve(status=WorktreeStatus.ACTIVE, head_commit=actual_head, dirty=False)
        except Exception:
            # Only remove the exact path and branch allocated by this call.
            if path.exists():
                subprocess.run(
                    ["git", "worktree", "remove", "--force", str(path)],
                    cwd=str(self.repository),
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            subprocess.run(
                ["git", "branch", "-D", branch],
                cwd=str(self.repository),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            raise

    def snapshot_commit(self) -> str:
        """A commit of the repository's *current working state*, built off to the side.

        A clean repository snapshots to ``HEAD``. Otherwise the commit holds
        ``HEAD`` plus every uncommitted and untracked, non-ignored change, built
        through a temporary index so the repository's own index, ``HEAD`` and
        working tree are never touched. A worker started from it sees what the
        parent sees.
        """
        head = self.head()
        if self.is_clean():
            return head
        try:
            excluded = ":(exclude)" + self.root.relative_to(self.repository).as_posix()
            pathspec = [".", excluded]
        except ValueError:
            pathspec = ["."]
        with tempfile.TemporaryDirectory(prefix="agenthicc-snapshot-") as scratch:
            env = {"GIT_INDEX_FILE": str(Path(scratch) / "index"), **_AGENT_IDENTITY}
            self._run(["read-tree", "HEAD"], env=env)
            self._run(["add", "-A", "--", *pathspec], env=env)
            tree = self._run(["write-tree"], env=env).splitlines()[0].strip()
            commit = self._run(
                ["commit-tree", tree, "-p", head, "-m", "agenthicc subagent snapshot"], env=env
            )
        return commit.splitlines()[0].strip()

    def commit_all(self, path: Path, message: str) -> str:
        """Commit everything in the worktree at *path*; return its ``HEAD``.

        Repository hooks are skipped: this is an automatic checkpoint of a
        worker's files, not a human commit.
        """
        self._run(["add", "-A"], cwd=path)
        staged = subprocess.run(
            ["git", "diff", "--cached", "--quiet"],
            cwd=str(path),
            capture_output=True,
            timeout=60,
            check=False,
        )
        if staged.returncode == 1:
            self._run(
                ["-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", message],
                cwd=path,
                env=_AGENT_IDENTITY,
            )
        return self.head(cwd=path)

    def changed_files(self, base: str, head: str, path: Path) -> list[str]:
        """Repository-relative paths that differ between *base* and *head*."""
        raw = self._run(["diff", "--name-only", "--no-renames", "-z", base, head], cwd=path)
        return [name for name in raw.split("\0") if name]

    def ignored_files(self, pathspecs: Sequence[str]) -> list[str]:
        """Untracked, git-ignored files of the repository matching *pathspecs*.

        Ignore rules come from ``.gitignore``, ``.git/info/exclude`` and the
        user's global excludes, exactly as git applies them. The paths are
        repository-relative. A pathspec that matches nothing yields nothing.
        """
        if not pathspecs:
            return []
        try:
            result = subprocess.run(
                [
                    "git",
                    "ls-files",
                    "--others",
                    "--ignored",
                    "--exclude-standard",
                    "-z",
                    "--",
                    *pathspecs,
                ],
                cwd=str(self.repository),
                capture_output=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeError(f"git ls-files failed to run: {exc}") from exc
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip()[:500]
            raise WorktreeError(f"git ls-files failed: {detail}")
        return [
            name.decode("utf-8", "surrogateescape") for name in result.stdout.split(b"\0") if name
        ]

    def diff_patch(self, base: str, head: str) -> bytes:
        """The binary-safe patch from *base* to *head*."""
        try:
            result = subprocess.run(
                [
                    "git",
                    "diff",
                    "--binary",
                    "--full-index",
                    "--no-renames",
                    "--no-ext-diff",
                    base,
                    head,
                ],
                cwd=str(self.repository),
                capture_output=True,
                timeout=120,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeError(f"git diff {base[:8]}..{head[:8]} failed: {exc}") from exc
        return result.stdout

    def apply_patch(self, patch: bytes) -> PatchResult:
        """Apply *patch* to the repository's working tree, all of it or none of it.

        Only the working tree changes: not the index, ``HEAD`` or any branch, and
        the tree need not be clean, so the caller's uncommitted work is kept.
        """
        if not patch:
            return PatchResult(ok=True)
        try:
            result = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=str(self.repository),
                input=patch,
                capture_output=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeError(f"git apply failed to run: {exc}") from exc
        if result.returncode == 0:
            return PatchResult(ok=True)
        stderr = result.stderr.decode("utf-8", "replace")
        paths: list[str] = []
        for line in stderr.splitlines():
            match = _APPLY_FAILED.match(line) or _APPLY_REJECTED.match(line)
            if match and match.group("path") not in paths:
                paths.append(match.group("path"))
        return PatchResult(ok=False, conflict_paths=tuple(paths), message=stderr.strip()[:2000])

    def inspect(self, record: WorktreeRecord) -> WorktreeInspection:
        path = Path(record.path).resolve()
        if not path.is_dir():
            raise WorktreeNotFound(record.worktree_id)
        head = self.head(cwd=path)
        clean = self.is_clean(cwd=path)
        commits = self._run(
            ["log", "--format=%H", f"{record.base_commit}..{head}"], cwd=path
        ).splitlines()
        files = self._run(
            ["diff", "--name-only", f"{record.base_commit}..{head}"], cwd=path
        ).splitlines()
        diff = self._run(["diff", "--no-ext-diff", f"{record.base_commit}..{head}"], cwd=path)
        result = WorkerResult(
            task_id=record.task_id,
            worker_session_id="",
            worktree_id=record.worktree_id,
            base_commit=record.base_commit,
            head_commit=head,
            commits=tuple(line for line in commits if line),
            changed_files=tuple(line for line in files if line),
            clean=clean,
            status="complete" if clean and head != record.base_commit else "incomplete",
        )
        return WorktreeInspection(record.evolve(head_commit=head, dirty=not clean), result, diff)

    def status(self, record: WorktreeRecord) -> WorktreeInspection:
        """Return the same machine-derived inspection under the public status API."""

        return self.inspect(record)

    def validate(self, record: WorktreeRecord) -> WorkerResult:
        """Validate a worker's immutable base and current Git evidence."""

        if Path(record.repository).resolve() != self.repository:
            raise WorktreeError("worktree belongs to a different repository")
        self.validate_base(record.base_commit)
        inspection = self.inspect(record)
        return inspection.result

    def complete(self, record: WorktreeRecord, *, worker_session_id: str = "") -> WorkerResult:
        inspection = self.inspect(record)
        result = inspection.result
        if not result.clean:
            return replace(result, worker_session_id=worker_session_id, status="dirty")
        return replace(result, worker_session_id=worker_session_id)

    def integrate(
        self,
        record: WorktreeRecord,
        *,
        expected_branch: str | None = None,
    ) -> IntegrationResult:
        """Merge a completed worker branch; preserve it on conflict."""

        self.ensure_clean()
        if not Path(record.path).is_dir():
            raise WorktreeNotFound(record.worktree_id)
        current_branch = self.branch()
        if expected_branch is not None and current_branch != expected_branch:
            raise WorktreeError(
                f"coordinator branch changed: expected {expected_branch}, found {current_branch}"
            )
        result = subprocess.run(
            ["git", "merge", "--no-edit", record.branch],
            cwd=str(self.repository),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode == 0:
            return IntegrationResult(
                ok=True,
                repository=str(self.repository),
                branch=record.branch,
                head_commit=self.head(),
                message=(result.stdout or result.stderr).strip(),
            )
        conflicts = self._run(["diff", "--name-only", "--diff-filter=U"], check=False).splitlines()
        # Abort only the coordinator merge.  The worker worktree is untouched.
        self._run(["merge", "--abort"], check=False)
        return IntegrationResult(
            ok=False,
            repository=str(self.repository),
            branch=record.branch,
            conflict_paths=tuple(line for line in conflicts if line),
            message=(result.stdout + result.stderr).strip()[:2000],
        )

    def rebase(self, record: WorktreeRecord, *, onto: str | None = None) -> IntegrationResult:
        """Rebase a worker branch while preserving the worker on conflict."""

        self.ensure_clean(cwd=Path(record.path))
        target = onto or self.branch()
        result = subprocess.run(
            ["git", "rebase", target],
            cwd=record.path,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode == 0:
            return IntegrationResult(
                True,
                str(self.repository),
                record.branch,
                self.head(cwd=Path(record.path)),
                message=result.stdout.strip(),
            )
        conflicts = self._run(
            ["diff", "--name-only", "--diff-filter=U"], cwd=Path(record.path), check=False
        ).splitlines()
        self._run(["rebase", "--abort"], cwd=Path(record.path), check=False)
        return IntegrationResult(
            False,
            str(self.repository),
            record.branch,
            conflict_paths=tuple(conflicts),
            message=(result.stdout + result.stderr).strip()[:2000],
        )

    def remove(self, record: WorktreeRecord, *, force: bool = False) -> WorktreeRecord:
        """Remove only an integrated, clean worktree unless force is explicit."""

        path = Path(record.path).resolve()
        if not force:
            inspection = self.inspect(record)
            if not inspection.result.clean:
                raise WorktreeDirtyError(f"refusing to remove dirty worker {record.worktree_id}")
            if record.status not in {WorktreeStatus.INTEGRATED, WorktreeStatus.REMOVED}:
                raise WorktreeError("worker may be removed only after successful integration")
        if path.exists():
            arguments = ["worktree", "remove"]
            if force:
                arguments.append("--force")
            arguments.append(str(path))
            self._run(arguments)
        self._run(["branch", "-D", record.branch], check=False)
        return record.evolve(status=WorktreeStatus.REMOVED, dirty=False)

    def recover(self) -> list[WorktreeRecord]:
        """Return Git's exact worktree view for reconciliation after a crash."""

        raw = self._run(["worktree", "list", "--porcelain"])
        records: list[WorktreeRecord] = []
        current: dict[str, str] = {}
        for line in [*raw.splitlines(), ""]:
            if line:
                key, _, value = line.partition(" ")
                current[key] = value
                continue
            path = current.get("worktree")
            head = current.get("HEAD", "")
            branch = current.get("branch", "").removeprefix("refs/heads/")
            if path and Path(path).resolve() != self.repository:
                records.append(
                    WorktreeRecord(
                        worktree_id=Path(path).name,
                        repository=str(self.repository),
                        path=str(Path(path).resolve()),
                        branch=branch,
                        base_commit="",
                        owner_session_id="",
                        task_id="",
                        status=WorktreeStatus.ORPHANED,
                        head_commit=head,
                        dirty=not self.is_clean(cwd=Path(path)),
                    )
                )
            current = {}
        return records
