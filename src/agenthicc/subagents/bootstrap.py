"""Preparing a pool worktree from the project (SUBAGENT-25).

A git worktree is a bare checkout: it holds the tracked files and the parent's
untracked, non-ignored ones, and nothing git ignores. A worker that runs there
has no ``.env`` and no installed dependencies. Two project-owned mechanisms
close that gap, each narrow on purpose:

* ``.worktreeinclude`` at the repository root lists git-ignored files to
  **copy** into each worktree (configuration and credentials a worker's tests
  need). It is a list of git glob pathspecs, one per line. Only files git
  itself reports as ignored are copied, so nothing tracked is shadowed and the
  copies stay ignored: a worker's edit to one never comes back to the parent.
* ``.agenthicc/environment.toml`` ``[[setup]]`` steps, the manifest the
  durable worktree system already uses (PRD-229), run in each worktree under
  that system's trust model: only when the exact manifest digest was trusted,
  inside Bubblewrap, never with an unreviewed command. Dependencies belong
  here: a copied virtualenv is not relocatable.

Both are switched off by ``subagents.worktree_bootstrap = false``. Every limit
here fails closed with a :class:`BootstrapError` naming the cause.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agenthicc.worktrees.environment import EnvironmentManifest, EnvironmentTrustStore
    from agenthicc.worktrees.manager import WorktreeManager

__all__ = [
    "INCLUDE_FILE",
    "BootstrapError",
    "BootstrapPlan",
    "IncludeSelection",
    "copy_included",
    "plan_bootstrap",
    "read_include_patterns",
    "run_worktree_setup",
    "select_included",
]

#: The repository-root file listing git-ignored files to copy into worktrees.
INCLUDE_FILE = ".worktreeinclude"

#: ``O_NOFOLLOW`` does not exist on Windows; the later ``lstat`` checks still apply there.
_NO_FOLLOW = 0 if sys.platform == "win32" else os.O_NOFOLLOW

MAX_INCLUDE_FILE_BYTES = 64 * 1024
MAX_INCLUDE_PATTERNS = 64
MAX_PATTERN_LENGTH = 512
#: Bounds on what one worktree receives. A match beyond them is a mistake in
#: the list (``node_modules/**``), not something to copy partially.
MAX_INCLUDED_FILES = 256
MAX_INCLUDED_FILE_BYTES = 8 * 1024 * 1024
MAX_INCLUDED_TOTAL_BYTES = 32 * 1024 * 1024


class BootstrapError(RuntimeError):
    """The worktree could not be prepared from the project; the cause is the message."""


@dataclass(frozen=True, slots=True)
class IncludeSelection:
    """The git-ignored files one worktree receives."""

    #: Repository-relative POSIX paths of regular files.
    paths: tuple[str, ...] = ()
    #: Matched paths that were not copied because they are not regular files.
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BootstrapPlan:
    """What to do to each new worktree, decided once per pool."""

    include: IncludeSelection
    #: The trusted manifest whose setup steps to run, or ``None``.
    setup: EnvironmentManifest | None = None
    #: Why a declared setup was not run, for the digest note; ``""`` when nothing to say.
    setup_note: str = ""


def read_include_patterns(repository: Path) -> tuple[str, ...]:
    """The pathspecs in the repository's ``.worktreeinclude``, validated.

    Blank lines and ``#`` comments are ignored. A pattern is a repository-relative
    git glob (``*`` does not cross ``/``; ``**`` does). Absolute paths, ``..``,
    ``.git``, pathspec magic (``:``), negation (``!``) and backslashes are
    refused so a list can only name files inside the repository.
    """
    path = repository / INCLUDE_FILE
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise BootstrapError(f"cannot read {INCLUDE_FILE}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise BootstrapError(f"{INCLUDE_FILE} must be a regular file")
    if info.st_size > MAX_INCLUDE_FILE_BYTES:
        raise BootstrapError(f"{INCLUDE_FILE} is larger than {MAX_INCLUDE_FILE_BYTES} bytes")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BootstrapError(f"cannot read {INCLUDE_FILE}: {exc}") from exc
    patterns: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        _validate_pattern(line, number)
        if line not in patterns:
            patterns.append(line)
    if len(patterns) > MAX_INCLUDE_PATTERNS:
        raise BootstrapError(f"{INCLUDE_FILE} lists more than {MAX_INCLUDE_PATTERNS} patterns")
    return tuple(patterns)


def _validate_pattern(pattern: str, number: int) -> None:
    where = f"{INCLUDE_FILE} line {number}"
    if len(pattern) > MAX_PATTERN_LENGTH or "\x00" in pattern or "\\" in pattern:
        raise BootstrapError(f"{where}: not a usable pattern")
    if pattern[0] in {":", "!", "/", "~"}:
        raise BootstrapError(f"{where}: {pattern[0]!r} is not allowed at the start of a pattern")
    parts = PurePosixPath(pattern).parts
    if ".." in parts or ".git" in parts:
        raise BootstrapError(f"{where}: a pattern may not name '..' or '.git'")


def _pathspec(pattern: str) -> str:
    # A trailing slash names a directory: everything below it.
    return ":(glob)" + (pattern + "**" if pattern.endswith("/") else pattern)


def select_included(manager: WorktreeManager, patterns: tuple[str, ...]) -> IncludeSelection:
    """The regular, git-ignored files *patterns* match, within the copy limits."""
    if not patterns:
        return IncludeSelection()
    from agenthicc.worktrees.manager import WorktreeError

    repository = manager.repository
    try:
        matched = manager.ignored_files([_pathspec(pattern) for pattern in patterns])
    except WorktreeError as exc:
        raise BootstrapError(f"cannot match {INCLUDE_FILE}: {exc}") from exc
    paths: list[str] = []
    skipped: list[str] = []
    total = 0
    for relative in sorted(set(matched)):
        if ".git" in PurePosixPath(relative).parts:
            continue
        source = repository / relative
        try:
            info = source.lstat()
        except OSError as exc:
            raise BootstrapError(f"cannot read included file {relative}: {exc}") from exc
        if not stat.S_ISREG(info.st_mode):
            skipped.append(relative)
            continue
        if not source.parent.resolve().is_relative_to(repository):
            raise BootstrapError(f"included file {relative} resolves outside the repository")
        if info.st_size > MAX_INCLUDED_FILE_BYTES:
            raise BootstrapError(
                f"included file {relative} is larger than {MAX_INCLUDED_FILE_BYTES} bytes"
            )
        total += info.st_size
        paths.append(relative)
        if len(paths) > MAX_INCLUDED_FILES:
            raise BootstrapError(
                f"{INCLUDE_FILE} matches more than {MAX_INCLUDED_FILES} files; narrow its patterns"
            )
        if total > MAX_INCLUDED_TOTAL_BYTES:
            raise BootstrapError(
                f"{INCLUDE_FILE} matches more than {MAX_INCLUDED_TOTAL_BYTES} bytes; "
                "narrow its patterns"
            )
    return IncludeSelection(tuple(paths), tuple(skipped))


def copy_included(repository: Path, worktree: Path, selection: IncludeSelection) -> tuple[str, ...]:
    """Copy *selection* from the parent into *worktree*; return the paths copied.

    Each file is opened without following links, must still be a regular file
    of the size that was checked, and is created exclusively, so a copy never
    overwrites or writes through anything the worktree already holds. Group and
    other write bits are dropped; the owner's bits are kept (a ``0600`` secret
    stays ``0600``).
    """
    root = worktree.resolve()
    no_follow = _NO_FOLLOW
    copied: list[str] = []
    for relative in selection.paths:
        source = repository / relative
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.parent.resolve().is_relative_to(root):
            raise BootstrapError(f"included file {relative} would be written outside the worktree")
        try:
            source_fd = os.open(source, os.O_RDONLY | no_follow)
        except OSError as exc:
            raise BootstrapError(f"cannot read included file {relative}: {exc}") from exc
        with os.fdopen(source_fd, "rb") as reader:
            info = os.fstat(reader.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_INCLUDED_FILE_BYTES:
                raise BootstrapError(f"included file {relative} changed while it was being copied")
            mode = stat.S_IMODE(info.st_mode) & ~0o022
            try:
                target_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow, mode)
            except OSError as exc:
                raise BootstrapError(f"cannot create included file {relative}: {exc}") from exc
            with os.fdopen(target_fd, "wb") as writer:
                shutil.copyfileobj(reader, writer)
            os.chmod(target, mode)
        copied.append(relative)
    return tuple(copied)


def plan_bootstrap(manager: WorktreeManager, trust_store: EnvironmentTrustStore) -> BootstrapPlan:
    """Decide, from the parent's repository, what each new worktree receives.

    A declared setup that was not trusted is *not an error*: the worktree is
    still isolated and the plan says why setup was left out. An unreadable
    include list or manifest is an error, so a broken project file is seen
    rather than silently ignored.
    """
    from agenthicc.worktrees.environment import EnvironmentManifestError, load_environment_manifest

    repository = manager.repository
    include = select_included(manager, read_include_patterns(repository))
    try:
        manifest = load_environment_manifest(repository)
    except EnvironmentManifestError as exc:
        raise BootstrapError(f"invalid .agenthicc/environment.toml: {exc}") from exc
    if manifest is None or not manifest.setup:
        return BootstrapPlan(include)
    if not trust_store.is_trusted(manifest):
        return BootstrapPlan(
            include,
            setup_note=(
                f"The setup steps in .agenthicc/environment.toml (SHA-256 {manifest.digest[:12]}) "
                "were not run in the worker worktrees because that exact manifest is not "
                "trusted. Review it and run `agenthicc worktrees trust . --confirm`."
            ),
        )
    return BootstrapPlan(include, setup=manifest)


def run_worktree_setup(
    manifest: EnvironmentManifest,
    worktree: Path,
    worktree_id: str,
    trust_store: EnvironmentTrustStore,
    cancel_event: threading.Event,
) -> None:
    """Run the trusted manifest's setup steps in *worktree*, or raise ``BootstrapError``.

    Blocking; call it from a thread. The manifest is read again from the
    worktree and must have the reviewed digest, so a worktree whose copy differs
    from the parent's is refused. When the project git-ignores ``.agenthicc/``
    the worktree has no manifest; the reviewed one is copied in first. Commands
    run through :class:`WorktreeEnvironment`: Bubblewrap-isolated on Linux, with
    ``sandbox_unavailable`` (fail closed) where that is missing.
    """
    from agenthicc.worktrees.environment import (
        MANIFEST_RELATIVE_PATH,
        EnvironmentError as EnvironmentFailure,
        WorktreeEnvironment,
    )

    target = worktree / MANIFEST_RELATIVE_PATH
    try:
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(manifest.path, target)
        receipt = WorktreeEnvironment(worktree, worktree_id, trust_store=trust_store).run_setup(
            approved=False,
            cancel_event=cancel_event,
            expected_manifest_digest=manifest.digest,
        )
    except (EnvironmentFailure, OSError) as exc:
        raise BootstrapError(f"environment setup could not run: {exc}") from exc
    if receipt is None or receipt.result == "succeeded":
        return
    failed = next((item for item in receipt.commands if item.result != "succeeded"), None)
    if failed is None:
        raise BootstrapError(f"environment setup {receipt.result}")
    detail = " ".join(part for part in (failed.error.strip(), failed.stderr.strip()[-300:]) if part)
    raise BootstrapError(
        f"environment setup step {failed.command_id!r} {failed.result}"
        + (f": {detail}" if detail else "")
    )
