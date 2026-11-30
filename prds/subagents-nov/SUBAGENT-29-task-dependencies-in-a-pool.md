---
title: "SUBAGENT-29: Task dependencies inside one pool"
status: In verification
version: 1.0.0
date: 2026-11-30
priority: P2
issue: "#62 (SUBAGENT-20 proposal E9)"
related_prds:
  - SUBAGENT-15
  - SUBAGENT-20
  - SUBAGENT-28
  - WFC-04
---

# SUBAGENT-29 — Task dependencies inside one pool

## Problem

A pool is a flat fan-out. "Review after implement" needs the parent model to
call `spawn_subagents` again once the implementer has finished: a round trip
through the model, a second pool, and a verifier that must be told what the
implementer did. SUBAGENT-20 proposed E9 (`depends_on`) with one constraint:
**it must not become a second workflow engine.** Anything with phases,
approvals or resumption stays a workflow.

## Scope

In scope: `id` and `depends_on` on a task of one `spawn_subagents` call.

Out of scope, and why:

- conditional edges, loops, retries of a branch, fan-in reducers, dynamic
  graphs: these are workflow features;
- a dependency across calls or pools: the graph lives and dies with the call;
- passing a dependency's changed files: a dependency's *applied* changes are in
  the workspace and the dependent's worktree is cut after them (below); no
  second channel is added;
- restarting dependents when a failed dependency is retried: each retry is
  explicit.

## Baseline

At SUBAGENT-28 (`ab11016`): `_SpawnTaskInput` has no ordering field; task IDs
are `task-<position>`; `SubagentPool._run` starts every worker under one
semaphore; every file-changing worker's worktree is cut up front from one
snapshot of the parent's workspace (`PoolIsolation.prepare`); `_aggregate`
leaves tasks that never started out of the succeeded/failed counts.
[Pool](../../src/agenthicc/subagents/pool.py),
[Isolation](../../src/agenthicc/subagents/isolation.py).

## Design

### The graph (`subagents/dependencies.py`)

A task gains `id` (default `task-<position>`; `[A-Za-z0-9][A-Za-z0-9_-]{0,31}`
because the ID is part of a branch and worktree name) and `depends_on`. One pure
function, `validate_dependencies`, checks the graph in a fixed order and returns
one `DependencyRefusal(code, message, task_ids)`:

`invalid_task_id`, `duplicate_task_id`, `invalid_dependency` (listed twice),
`workflow_task_dependency`, `self_dependency`, `unknown_dependency`,
`dependency_cycle` (the message gives the path, closed on its first task; the
search is iterative so a long chain cannot exhaust the interpreter's stack).

`spawn_subagents` calls it before any worker, panel row, ledger entry or
provider call exists and returns `status="refused"`, `error_code`, `error` and
`task_ids`. `SubagentPool.__init__` calls the same function and raises
`SubagentAdmissionError` for a direct caller; there is no second implementation.
A task that runs a workflow takes no dependencies: its input is its workflow
parameters.

### Scheduling (`SubagentPool._bounded`)

Each task has a finished event, set in a `finally` around the task, so a worker
that dies without a result still releases its dependents (which then see no
result and fail).

1. A dependent waits **before** taking a semaphore slot, so a waiting task holds
   none and `max_concurrent = 1` cannot deadlock. The wait also ends on the
   task's own stop request; the existing pre-start stop handling then records
   it as cancelled or drained, unchanged.
2. When every dependency has finished, the first one whose stored result is not
   `ok` fails the dependent with `error_code="dependency_failed"`,
   `not_started=True`, naming the dependency and why it failed. A dependent of
   that dependent fails the same way, so the chain is transitive.
3. Otherwise `_start_dependent` appends each dependency's result, in the order
   listed, to the task's context under a heading that marks it **untrusted
   worker output** (text, structured value as compact JSON, each cut at 20,000
   characters with a marker; the complete result stays in the journal).

A `dependency_failed` or `isolation_unavailable` task counts as **failed** in the
pool's totals and its reason is in the digest; a worker stopped before it started
still lands under "Not started", as before.

### Worktrees

A worktree cut up front from the pool's snapshot would not contain what the
implementer applied, so the verifier would verify the old tree. A dependent's
worktree is therefore cut when it starts (`PoolIsolation.prepare` is called
again for it, from a fresh snapshot of the workspace that now holds the applied
changes of every dependency). `prepare` now waits for the patch lock while it
snapshots, so it never reads a half-applied workspace, and its all-or-nothing
cleanup removes only the worktrees of its own call. If the late worktree cannot
be cut the dependent fails with `isolation_unavailable` rather than running in
the shared workspace.

### Resume fingerprint

A task in an edge (a dependent or a dependency) contributes its ID and
`depends_on` to the call's fingerprint; a call without dependencies hashes as
before, order-insensitive.

## Acceptance criteria

| ID | Criterion | Evidence |
| --- | --- | --- |
| B1 | Each graph fault is refused with its named code and task ids, before any worker, at the tool and at the pool. | `tests/unit/test_subagent_dependencies.py` |
| B2 | A 2,000-task chain validates and closing it is a cycle. | same |
| B3 | A dependent starts only after its dependency, receives its result as untrusted context, and a join waits for all of its dependencies. | same |
| B4 | A waiting dependent holds no slot (`max_concurrent = 1`, dependent listed first). | same |
| B5 | A failed dependency fails dependents transitively with `dependency_failed` naming it; unrelated tasks still run; totals count them failed. | same |
| B6 | Stopping a waiting task ends its wait. | same |
| B7 | Retrying a failed dependency and then its dependent runs the dependent with the dependency's result. | same |
| B8 | A dependent's worktree holds its dependency's applied changes; an uncuttable one fails `isolation_unavailable`; up-front worktrees skip dependents. | same |
| B9 | A graph changes the resume fingerprint; a call without one does not. | same |

## Implementation sequence

1. `subagents/dependencies.py` and its tests.
2. `SubagentTask.depends_on`, pool validation and scheduling, aggregation.
3. `PoolIsolation.prepare` lock and scoped cleanup; deferred worktrees.
4. Tool schema, parsing, refusal, fingerprint.
5. Guide, architecture note, `llms-full.txt`.
