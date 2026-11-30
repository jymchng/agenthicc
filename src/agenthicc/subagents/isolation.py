"""Per-worker git worktrees for parallel subagent pools (SUBAGENT-15).

Workers that can change files run in one shared directory by default, so two of
them editing the same path race and the last write silently wins. A
:class:`PoolIsolation` gives each working worker its own git worktree, based on
one snapshot of the parent's *current* working state (uncommitted and untracked
files included), and afterwards applies each worker's changes back to the
parent's workspace atomically and in task order.

Nothing here changes a tool: every tool family derives its root from the
task-local workspace policy, so a worker that binds a policy over its worktree
reads, writes, runs commands and uses git there. The parent's index, ``HEAD``
and branch are never touched; results come back as patches, not merge commits.

The git work is blocking, so every public coroutine runs it in a thread.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from agenthicc.subagents.bootstrap import (
    BootstrapError,
    BootstrapPlan,
    IncludeSelection,
    copy_included,
    plan_bootstrap,
    run_worktree_setup,
)
from agenthicc.worktrees.manager import RepositoryError, WorktreeError, WorktreeManager
from agenthicc.worktrees.model import WorktreeRecord

if TYPE_CHECKING:
    from agenthicc.worktrees.environment import EnvironmentTrustStore

__all__ = [
    "IsolationError",
    "IsolationMode",
    "PoolIsolation",
    "WorkerHarvest",
    "WorkerIntegration",
    "WorkerWorkspace",
    "git_repository_for",
]

log = logging.getLogger(__name__)

#: ``subagents.isolation``: isolate when it helps, always, or never.
IsolationMode = Literal["auto", "worktree", "shared"]

#: What happened to a worker's changes when the pool finished.
IntegrationState = Literal["applied", "conflict", "kept", "none"]


class IsolationError(RuntimeError):
    """The pool's worktrees could not be created; no worker was started."""


@dataclass(frozen=True, slots=True)
class WorkerWorkspace:
    """One worker's isolated working directory."""

    task_id: str
    #: The directory the worker's tools resolve paths against (the worktree,
    #: plus the parent's own subdirectory when it was not the repository root).
    path: Path
    #: The worktree's top-level directory.
    root: Path
    branch: str
    #: What the worker's changes are measured against: the snapshot of the
    #: parent's state, or the commit that records the worktree after setup.
    base_commit: str
    #: Git-ignored files copied in from ``.worktreeinclude`` (SUBAGENT-25).
    included: tuple[str, ...] = ()
    #: Whether trusted setup steps ran in this worktree before the worker started.
    setup_ran: bool = False


@dataclass(frozen=True, slots=True)
class WorkerHarvest:
    """What git recorded a worker changing, whatever tool changed it."""

    changed_paths: tuple[str, ...]
    head_commit: str


@dataclass(frozen=True, slots=True)
class WorkerIntegration:
    """The fate of one worker's changes."""

    state: IntegrationState
    conflict_paths: tuple[str, ...] = ()
    message: str = ""
    #: Where the work is preserved, for ``kept`` and ``conflict``.
    branch: str = ""
    workspace: str = ""


def git_repository_for(workspace_root: Path) -> Path | None:
    """The git top level containing *workspace_root*, or ``None`` outside a repository."""
    try:
        return WorktreeManager._resolve_repository(workspace_root)
    except RepositoryError:
        return None


class PoolIsolation:
    """The worktrees of one subagent pool: prepare, harvest, integrate, clean up."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        session_id: str,
        pool_id: str,
        worktree_root: Path | None = None,
        bootstrap: bool = True,
        trust_store: EnvironmentTrustStore | None = None,
    ) -> None:
        self._workspace_root = workspace_root.resolve()
        self._session_id = session_id or "session"
        self._pool_id = pool_id
        try:
            self._manager = WorktreeManager(self._workspace_root, root=worktree_root)
        except RepositoryError as exc:
            raise IsolationError(str(exc)) from exc
        try:
            self._subdirectory = self._workspace_root.relative_to(self._manager.repository)
        except ValueError:  # symlinked checkout: fall back to the repository root
            self._subdirectory = Path()
        self._bootstrap = bootstrap
        self._trust_store = trust_store
        self._notes: list[str] = []
        self._records: dict[str, WorktreeRecord] = {}
        self._harvests: dict[str, WorkerHarvest] = {}
        self._preserved: set[str] = set()
        #: Workers apply their patches one at a time, each on top of the last.
        self._apply_lock = asyncio.Lock()

    @property
    def repository(self) -> Path:
        """The parent repository's top-level directory."""
        return self._manager.repository

    @property
    def notes(self) -> tuple[str, ...]:
        """What the parent should be told about how the worktrees were prepared."""
        return tuple(self._notes)

    async def prepare(self, task_ids: Sequence[str]) -> dict[str, WorkerWorkspace]:
        """Snapshot the parent's working state and create one worktree per task.

        Each worktree is then prepared from the project (SUBAGENT-25): the
        git-ignored files ``.worktreeinclude`` lists are copied in and the
        trusted setup steps of ``.agenthicc/environment.toml`` run, before any
        worker starts. What setup changed is committed as the worktree's base,
        so it is never mistaken for the worker's own edits.

        All-or-nothing: when any worktree cannot be created or prepared, those
        this call already created are removed (earlier ones stay) and
        :class:`IsolationError` names the cause. A pool may call this again for a
        task that starts later, so a dependent's worktree begins from the work
        its dependencies already applied (SUBAGENT-29) and is prepared like the
        first ones; worktrees made by earlier calls are not touched again. The
        snapshot waits for any patch being applied, so it never reads a
        half-applied workspace.
        """
        plan = BootstrapPlan(include=IncludeSelection())
        if self._bootstrap:
            try:
                plan = await asyncio.to_thread(
                    plan_bootstrap, self._manager, self._environment_trust()
                )
            except BootstrapError as exc:
                raise IsolationError(str(exc)) from exc
        try:
            async with self._apply_lock:
                base = await asyncio.to_thread(self._manager.snapshot_commit)
        except WorktreeError as exc:
            raise IsolationError(f"could not snapshot the workspace: {exc}") from exc
        created: list[str] = []

        async def _remove_created() -> None:
            await self.cleanup(frozenset(t for t in self._records if t not in created))

        try:
            for task_id in task_ids:
                record = await asyncio.to_thread(
                    self._manager.create,
                    parent_session_id=self._session_id,
                    task_id=f"{self._pool_id[:8]}-{task_id}",
                    base_commit=base,
                    require_clean=False,
                )
                self._records[task_id] = record
                created.append(task_id)
            included = {
                task_id: await asyncio.to_thread(
                    copy_included, self.repository, Path(self._records[task_id].path), plan.include
                )
                for task_id in created
            }
            if plan.setup is not None:
                await self._run_setup(plan, created)
        except BootstrapError as exc:
            await _remove_created()
            raise IsolationError(str(exc)) from exc
        except asyncio.CancelledError:
            await _remove_created()  # setup can run for minutes; leave nothing behind
            raise
        except Exception as exc:
            await _remove_created()
            raise IsolationError(f"could not create a worker worktree: {exc}") from exc
        if plan.setup_note and plan.setup_note not in self._notes:
            self._notes.append(plan.setup_note)
        workspaces: dict[str, WorkerWorkspace] = {}
        for task_id in task_ids:
            record = self._records[task_id]
            root = Path(record.path)
            workspaces[task_id] = WorkerWorkspace(
                task_id=task_id,
                path=root / self._subdirectory,
                root=root,
                branch=record.branch,
                base_commit=record.base_commit,
                included=included[task_id],
                setup_ran=plan.setup is not None,
            )
        return workspaces

    def _environment_trust(self) -> EnvironmentTrustStore:
        if self._trust_store is None:
            from agenthicc.worktrees.environment import EnvironmentTrustStore

            self._trust_store = EnvironmentTrustStore()
        return self._trust_store

    async def _run_setup(self, plan: BootstrapPlan, task_ids: Sequence[str]) -> None:
        """Run the trusted setup in each of *task_ids*' new worktrees at once, then record the result.

        Cancelling the pool's start stops the commands. The worktree's state
        after setup becomes its base commit.
        """
        manifest = plan.setup
        assert manifest is not None
        trust = self._environment_trust()
        cancel = threading.Event()
        pending = {
            task_id: asyncio.create_task(
                asyncio.to_thread(
                    run_worktree_setup,
                    manifest,
                    Path(record.path),
                    record.worktree_id,
                    trust,
                    cancel,
                )
            )
            for task_id, record in ((t, self._records[t]) for t in task_ids)
        }
        try:
            await asyncio.gather(*pending.values())
        except BaseException:
            cancel.set()
            await asyncio.gather(*pending.values(), return_exceptions=True)
            raise
        for task_id in task_ids:
            record = self._records[task_id]
            head = await asyncio.to_thread(
                self._manager.commit_all, Path(record.path), "agenthicc subagent environment setup"
            )
            self._records[task_id] = record.evolve(base_commit=head)

    async def harvest(self, task_id: str) -> WorkerHarvest:
        """Commit a worker's changes on its branch and list what changed."""
        record = self._records[task_id]
        path = Path(record.path)
        head = await asyncio.to_thread(
            self._manager.commit_all, path, f"agenthicc subagent {task_id}"
        )
        changed = await asyncio.to_thread(
            self._manager.changed_files, record.base_commit, head, path
        )
        harvest = WorkerHarvest(changed_paths=tuple(changed), head_commit=head)
        self._harvests[task_id] = harvest
        return harvest

    def preserve(self, task_id: str) -> None:
        """Keep *task_id*'s worktree and branch through :meth:`cleanup`."""
        self._preserved.add(task_id)

    async def release_if_clean(self, task_id: str) -> None:
        """Release a consumed authoring worktree after its remaining edits are checked."""
        record = self._records[task_id]
        if await asyncio.to_thread(self._manager.is_clean, cwd=Path(record.path)):
            self._preserved.discard(task_id)

    async def integrate_one(self, task_id: str, succeeded: bool) -> WorkerIntegration:
        """Apply one finished worker's changes to the parent's workspace.

        Called as each worker finishes, so the worker's own result already
        carries the outcome. The patch applies on top of whatever earlier
        workers applied, so edits to different parts of one file compose and
        only genuine overlaps conflict; when two overlap, the one that finishes
        first is applied. A patch that does not apply is reported with its
        paths, and its worktree and branch are kept; so are those of a failed
        worker that changed something.
        """
        record = self._records.get(task_id)
        harvest = self._harvests.get(task_id)
        if record is None or harvest is None or not harvest.changed_paths:
            return WorkerIntegration(state="none")
        if not succeeded:
            self._preserved.add(task_id)
            return WorkerIntegration(
                state="kept",
                message="the worker failed; its changes were not applied",
                branch=record.branch,
                workspace=record.path,
            )
        async with self._apply_lock:
            patch = await asyncio.to_thread(
                self._manager.diff_patch, record.base_commit, harvest.head_commit
            )
            applied = await asyncio.to_thread(self._manager.apply_patch, patch)
        if applied.ok:
            return WorkerIntegration(state="applied")
        self._preserved.add(task_id)
        return WorkerIntegration(
            state="conflict",
            conflict_paths=applied.conflict_paths,
            message=applied.message,
            branch=record.branch,
            workspace=record.path,
        )

    async def integrate(
        self,
        outcomes: Sequence[tuple[str, bool]],
    ) -> dict[str, WorkerIntegration]:
        """Integrate several workers in the order given (see :meth:`integrate_one`)."""
        return {task_id: await self.integrate_one(task_id, ok) for task_id, ok in outcomes}

    async def cleanup(self, preserve: AbstractSet[str] | None = None) -> None:
        """Remove every worktree and branch this pool made except preserved ones.

        With no argument, the preserved set is the workers whose changes were
        kept or conflicted (:meth:`integrate_one`).
        """
        keep = self._preserved if preserve is None else preserve
        for task_id, record in list(self._records.items()):
            if task_id in keep:
                continue
            try:
                await asyncio.to_thread(self._manager.remove, record, force=True)
            except WorktreeError:
                log.warning("could not remove worktree %s", record.path, exc_info=True)
            self._records.pop(task_id, None)
