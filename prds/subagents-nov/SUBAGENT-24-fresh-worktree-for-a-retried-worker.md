---
title: "SUBAGENT-24: A retried file-changing worker gets a fresh worktree"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P2
related_prds:
  - SUBAGENT-11
  - SUBAGENT-15
  - SUBAGENT-20
  - SUBAGENT-25
issue: https://github.com/jymchng/agenthicc/issues/55
---

# SUBAGENT-24 — A retried file-changing worker gets a fresh worktree

Proposal E2 of [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md)
(gap G10), labelled `should-implement` by the owner.

## Problem

[SUBAGENT-15](../SUBAGENT-15-worktree-isolated-parallel-implementation.md)
gives each file-changing worker of a pool its own git worktree, so two workers
editing one path cannot silently overwrite each other. A worker that failed or
was cancelled can be run again with `retry_subagent` (the model) or the panel's
retry key (the operator). That second attempt lost the isolation. The guide said
so: "A retry of a worker runs in your workspace, not in a fresh worktree."

The inconsistency has two bad effects.

1. The retry edits the parent's real workspace directly, with no patch to
   review and no conflict report. An edit that the first attempt would have
   had applied atomically (`git apply`, all or nothing) is now written in
   place, file by file.
2. The retry can race whatever else changes that workspace: the parent turn,
   a worker of another pool, or a sibling retried at the same time. That is the
   exact failure SUBAGENT-15 exists to prevent.

## Current behavior and diagnosis

Source baseline is `8517ab0`.

1. `SubagentPool._prepare_isolation` runs once, from `SubagentPool.run`, and
   makes a `PoolIsolation` with one worktree per file-changing worker. The
   pool's `finally` calls `_release_isolation`, which clears `_isolation` and
   `_workspaces`. After the pool ends, no worker has a workspace.
2. `SubagentPool.retry_worker` only called `_prepare_isolation` for a workflow
   worker (`task.workflow is not None`). An ordinary worker went straight to
   `_make_worker`, which binds a workspace only when `_workspaces` holds one,
   and it held none. The worker therefore ran with the session's own workspace
   policy.
3. Retrying a worker is allowed only after the pool has finished, so the
   siblings of the retried worker are not the racing party. The racing parties
   are the parent turn and other pools, which is why this matters even for a
   one-worker retry.
4. `_prepare_isolation` also has a size rule: in `auto` mode it isolates only
   when two or more workers can change files. Called with the one retried
   task, that rule would never isolate, so reusing the call as it stood would
   have been wrong as well.
5. A failed attempt whose changes could not be applied is kept: its worktree and
   branch stay on disk and its `SubagentResult` names them
   (`branch`, `workspace`). Worktree and branch names carry a random id, so a
   new worktree never collides with a kept one.

## Decision

A retry prepares isolation **exactly as its first attempt did**:

- If the first attempt ran in its own worktree, the retry runs in a new one,
  whatever the pool's size is now and under whichever of `auto` or `worktree`
  is configured. The reason to keep the rule "exactly as the first attempt" and
  not "whenever the worker can change files" is that it is the one rule that
  never surprises: a worker that ran shared because the pool had a single
  writer, and was reported as such in the digest note, is retried shared.
- If the first attempt ran shared, the retry runs shared.
- A retry that needs a worktree and cannot get one is **refused**, never run
  shared. The first attempt could fall back to shared with a note, because no
  one had been promised isolation yet. A retry has been promised it, and a
  silent fall back would reintroduce the race this PRD removes.

The fresh worktree is cut from a **new snapshot of the parent's current working
state** (`WorktreeManager.snapshot_commit`), not from the failed attempt's
branch and not from the first attempt's base. It therefore contains whatever
other workers applied and whatever the parent changed since. It does not contain
the failed attempt's unapplied edits, which stay on that attempt's kept branch.
The operator or model can still read them, and the retry's instructions are the
same task.

The failed attempt's kept worktree and branch are evidence and are not touched
by the retry, nor removed when the retry's own worktree is cleaned up. They stay
until someone removes them, as they do today.

## Design

- `SubagentPool._isolated_tasks: set[str]` records, for the life of the pool,
  every worker that was given a worktree. It survives `_release_isolation`.
- `_prepare_isolation(selected, *, retry=False)`. With `retry=True` the
  candidate workers are the selected tasks that are in `_isolated_tasks` (and
  are neither workflow tasks nor refused workflow tasks); the "two or more
  writers" rule and the `_can_change_workspace` probe do not apply; `shared`
  mode still isolates nothing. A failure to create the worktree raises
  `SubagentAdmissionError("the retry needs its own worktree, as the first
  attempt had, but <reason>")` instead of falling back.
- `retry_worker` calls `_prepare_isolation((task,), retry=True)` when the task is
  a workflow task or was isolated; on any failure it releases what it made and
  removes the pool from `_ACTIVE_POOLS` before re-raising, so the pool is exactly
  as it was and the lifecycle's attempt counter has not moved. The existing
  `finally` releases the retry's worktree, and the existing per-worker
  integration (`_integrate`) harvests the worktree and applies its patch with
  `git apply`, reporting `integration_conflict` as it does for a first attempt.
- Callers handle the new refusal and report its reason:
  `retry_subagent` returns `{"ok": false, "error": <reason>}` to the model, and
  the TUI shows "Cannot retry: <reason>".

Nothing is added to the kernel state, the events or the journal: the retry's
worktree is runtime state of the pool, like the first attempt's.

## Acceptance criteria

| ID | Criterion | Evidence |
|---|---|---|
| A1 | A retry of a worker that ran isolated runs in a worktree that is neither the parent's workspace nor the first attempt's worktree. | `test_a_retry_of_an_isolated_worker_runs_in_a_fresh_worktree_of_the_current_state` |
| A2 | The retry's worktree is cut from the parent's current state, including what siblings applied after the first attempt. | same test, `alpha.py` is present at the retry's first provider call |
| A3 | The retry's patch is applied back like any worker's, and no worktree or branch is left behind. | same test |
| A4 | A failed attempt's kept branch and worktree survive the retry untouched, and the retry does not start from its unapplied edit. | `test_a_retry_after_a_kept_failed_attempt_leaves_that_attempt_untouched` |
| A5 | A worker that ran shared is retried shared. | `test_a_retry_of_a_shared_worker_stays_shared` |
| A6 | Under `subagents.isolation = "worktree"` a single worker is retried isolated. | `test_a_retry_in_worktree_mode_isolates_a_single_worker` |
| A7 | A retry that cannot get its worktree is refused with a named reason, runs no worker, leaves the attempt counter and the active-pool registry as they were, and leaves no worktree. | `test_a_retry_that_cannot_get_its_worktree_is_refused_not_run_shared` |
| A8 | The model-facing `retry_subagent` tool reports the refusal instead of raising. | `test_a_retry_that_cannot_isolate_is_reported_to_the_model_with_its_reason` |

## Out of scope

- Starting the retry from the failed attempt's branch (continuing its work).
  That is a different feature: it would carry a half-finished edit into a
  worker whose job is to redo the task. The kept branch remains for a person to
  inspect or cherry-pick.
- Removing a failed attempt's kept worktree. SUBAGENT-15 keeps it on purpose.
- Isolating a worker that ran shared because the pool had a single writer.
  That choice is made at admission and reported in the digest.

## Documentation

`docs/guides/subagents.md` (limits of isolation, retry), `llms-full.txt`
(`SubagentPool.retry_worker`), and `architecture/08-subagents-and-worktrees.md`.
