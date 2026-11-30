---
title: "SUBAGENT-28: Per-task model and effort"
status: In verification
version: 1.0.0
date: 2026-11-30
priority: P2
issue: "#61 (SUBAGENT-20 proposal E8)"
related_prds:
  - SUBAGENT-15
  - SUBAGENT-20
  - SUBAGENT-29
  - SUBAGENT-30
  - prd-197
  - prd-267
---

# SUBAGENT-28 — Per-task model and effort

## Problem

`spawn_subagents` takes one `model` and one `effort` for the whole call. A pool
that sends a search to a cheap model and a design to a strong one cannot say so:
the parent must make two calls, and the pool then loses its single fan-out and
its single result. SUBAGENT-20 proposed E8 (`timeout_s`, `model`, `effort`,
`max_turns` per task, and a pool token budget). The owner's decision on
issue #61 narrows it: **add `model` and `effort` only; the rest do not get
added.**

## Scope

In scope: a task's own `model` and `effort`.

Out of scope, by the owner's decision on #61, and not built:

- a per-task `timeout_s`. Subagents have no time limit of any kind, neither
  per task, per call nor per role (SUBAGENT-31), and none is added here;
- a per-task `max_turns`;
- a pool or worker token or cost budget (`subagents/usage.py` keeps saying
  that workers have no limits);
- per-call `isolation`, which SUBAGENT-15 left to the operator.

Because no budget is added, the E8 risk "a budget that stops a worker needs a
named failure reason and must keep its changes recoverable" does not arise.

## Baseline

At `8517ab0`:

- `spawn_subagents(tasks, max_concurrent, timeout_s, model, effort)` (the
  `timeout_s` is removed by SUBAGENT-31): `model`
  and `effort` are call-wide and exist in the schema only when the operator sets
  `subagents.allow_call_overrides`. [Tool](../../src/agenthicc/subagents/tool.py).
- `SubagentPool` and `SubagentWorker` each took `call_model` and `call_effort`
  and passed one pair to every worker. `_worker_model` and `_worker_effort`
  resolved call, then type, then operator default, then parent.
  [Pool](../../src/agenthicc/subagents/pool.py).
- `_SpawnTaskInput` had `type`, `task`, `context`, `workflow`, `params`.

## Design

### One validation, one place

`model` and `effort` become optional keys of a task. They follow exactly the
rules of the call-wide values, and share their code (`_checked_model`,
`_checked_effort` in `subagents/tool.py`):

- Both need `subagents.allow_call_overrides`. Without it the schema omits them
  from the task item and a supplied value is refused, naming
  `tasks[i].model` or `tasks[i].effort` and the setting.
- A model is an identifier on the **session provider**. A provider qualifier
  must name that provider, and the model must pass `subagents.allowed_models`.
  (SUBAGENT-30 widens "session provider" for a task that names a profile.)
- An effort is a value of the `agenthicc.effort` ladder.
- The task's value overrides the call-wide value **for that task alone**. A task
  with neither takes the call-wide value, and a task with no value at all keeps
  the role, operator and parent resolution that exists today.

Every failure names its task and field and happens before any panel row,
ledger entry, worker or provider call exists.

### Replace, do not layer

The call-wide values do not travel to the pool any more. `spawn_subagents`
resolves them into each `SubagentTask.model` / `SubagentTask.effort`, and the
pool and worker read only the task. Deleted: `call_model` and `call_effort`
from `SubagentPool.__init__`, `SubagentWorker.__init__` and `run_pool`; the
helpers `_worker_model` and `_worker_effort` take `task_model` and
`task_effort`. The resume fingerprint hashes each task's resolved model and
effort, so a changed routing never reuses a cached result.

### Evidence

The `SubagentStarted` event carries the `model` and `effort` the runtime
resolved for the worker, computed with the same helpers the worker uses. The
usage ledger already records provider and model per worker.

## Acceptance criteria

| ID | Criterion | Evidence |
| --- | --- | --- |
| A1 | A task's `model` and `effort` reach its worker and override the call-wide values for that task only. | `tests/unit/test_subagent_task_options.py` |
| A2 | Without `allow_call_overrides` the task schema has neither field and a supplied one is refused naming the task and field. | same file |
| A3 | An unknown identifier, a foreign provider, a model outside `allowed_models` and an effort outside the ladder are each refused naming `tasks[i].<field>`. | same file |
| A4 | No other per-task option exists in the schema. | same file |
| A5 | Two routings never share a resume fingerprint. | same file |
| A6 | A worker whose task model is outside the pool allow-list fails by name and runs nothing. | same file |
| A7 | `SubagentStarted` reports the resolved model and effort. | same file |
| A8 | `grep -rn "call_model\|call_effort" src/agenthicc/subagents/pool.py` finds nothing. | grep |

## Implementation sequence

1. `SubagentTask.model` / `.effort`; rename the resolver arguments; delete the
   pool-wide values from `SubagentPool`, `SubagentWorker` and `run_pool`.
2. Validate in `spawn_subagents` through the shared helpers; widen the task
   schema; hash the routing into the fingerprint.
3. Update the tests that constructed the removed parameters.
4. Update the subagent and configuration guides, the architecture note and
   `llms-full.txt`.
