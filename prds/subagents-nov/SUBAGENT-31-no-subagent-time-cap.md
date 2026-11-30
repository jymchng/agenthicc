---
title: "SUBAGENT-31: No subagent time cap"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P1
supersedes:
  - SUBAGENT-21
related_prds:
  - SUBAGENT-06
  - SUBAGENT-09
  - SUBAGENT-12
  - SUBAGENT-19
  - SUBAGENT-21
---

# SUBAGENT-31 — No subagent time cap

Supersedes [SUBAGENT-21](SUBAGENT-21-role-timeout-when-a-spawn-gives-none.md).
Owner decision, final: subagents have **no time cap at all and no per-role time
cap**. A worker runs until it finishes, fails, or is stopped on purpose.

## Problem

Earlier work removed the subagent turn, tool-call, iteration, token and budget
limits but kept one wall-clock deadline per worker. It was spelled three ways:
`spawn_subagents(timeout_s=...)` (an hour by default), the pool and worker
`timeout_s` parameters behind it, and `SubagentTypeSpec.max_turn_time_s`, with
shorter values on built-in roles (implementer 180 s, executor 300 s, tester 180
s, documenter and verifier 150 s). A worker that was still making progress was
therefore ended as `timed out after 3600s` (or `180s`). SUBAGENT-21 then fixed
the *precedence* of those numbers so the role's short limit applied to a spawn
that named none. That made work end sooner, which is the opposite of the owner's
direction.

## Current behavior and diagnosis

Baseline is `cedbf3c` (`origin/main`, the merge of SUBAGENT-21).

1. [`spawn_subagents`](../../src/agenthicc/subagents/tool.py) took an optional
   `timeout_s`, validated it with `pool._validate_timeout_s` and passed it to
   `SubagentPool`.
2. [`SubagentPool`](../../src/agenthicc/subagents/pool.py) and `run_pool` stored
   it and handed it to every `SubagentWorker`, first attempt and retries alike.
3. `SubagentWorker._run` wrapped `_execute()` in `asyncio.wait_for` with the
   call's value, else the role's `max_turn_time_s`, and turned
   `asyncio.TimeoutError` into a failed `SubagentResult` with
   `stop_reason="timeout"`.
4. `WorkerState.timeout_s` and `timeout_ratio`, `STUCK_TIMEOUT_FRACTION` and
   `SubagentPoolState.stuck_workers` existed only to compare elapsed time with
   that limit; the pool-completed event carried `stuck_workers`, and
   `pool_opened` carried a `timeout_s` per worker (added by SUBAGENT-21).
5. `DEFAULT_SUBAGENT_TIMEOUT_S` (3600) was the default of both the tool and
   `SubagentTypeSpec.max_turn_time_s`, and was exported from
   `agenthicc.subagents`.

## Scope

In scope: everything in items 1 to 5, the documents that describe them, and the
tests that built on them.

Out of scope, deliberately unchanged because they are not a worker's time cap:

- `ask_parent` / `ask_peer` question timeouts and the message TTL
  (`message_timeout_s`);
- the parent's `collect_subagent_results(wait=true, timeout_s=...)` wait, capped
  by `subagents.collect_wait_max_s`;
- the provider request timeout (`[execution] timeout_s`) and the parent turn
  watchdog (`[execution] turn_timeout_s`);
- `stop_grace_s`, which bounds cancelled-worker cleanup, not worker run time;
- tool, command and background-terminal timeouts, which belong to the tool or
  command, not to the worker that calls it.

## Design

Replaced, not layered. Nothing keeps the old name, an alias, an ignored
parameter, or a fallback branch.

1. `spawn_subagents` has no `timeout_s`. `SubagentPool`, `SubagentWorker` and
   `run_pool` take none; `_validate_timeout_s` is deleted. The worker awaits
   `_execute()` directly.
2. The `timeout` result is gone: no code produces `stop_reason="timeout"` or
   `timed out after <n>s` for a worker. A worker ends by finishing, failing, or
   being cancelled (`stop_subagents`, the panel, `agenthicc agents stop-worker`,
   session shutdown).
3. `SubagentTypeSpec.max_turn_time_s`, `DEFAULT_SUBAGENT_TIMEOUT_S` (and its
   export) and every per-role value are deleted.
4. The stuck-worker diagnostics are deleted: `WorkerState.timeout_s`,
   `WorkerState.timeout_ratio`, `STUCK_TIMEOUT_FRACTION`,
   `SubagentPoolState.stuck_workers`, and the `stuck_workers` field of the
   pool-completed event. `pool_opened` carries no `timeout_s`, neither pool-wide
   nor per worker. `elapsed_s` and `wall_clock_s` stay: they measure, they do not
   judge. A worker that is still working shows as running however long that is.
5. **Old data still loads.** A `pool_opened` event persisted before this change
   carries `timeout_s` (per worker, and pool-wide before SUBAGENT-21), and a
   `pool_completed` carries `stuck_workers`. Readers (the kernel reducer, the
   scroll renderer, the Agents hub transcript line) read named fields only and
   ignore the rest, so those events replay unchanged. The resume fingerprint
   (`_tasks_fingerprint`) never included a time limit, so a cached pool result
   written under the old cap is still found by the same call; the journal's
   `subagent_pool_*` records never stored one either.

## Failure behavior

- A hung worker is no longer ended by a clock. The operator sees it as running
  with its activity in the panel or hub and stops it on purpose. This is the
  accepted trade-off of the owner's decision.
- `spawn_subagents` has no `timeout_s` argument and its description no longer
  offers one; a caller that passes it gets the same error as for any other
  unknown argument.
- A configuration or role definition that sets a time limit for a worker has no
  field to set (`SubagentTypeSpec` takes no `max_turn_time_s`).

## Acceptance criteria and verification

| ID | Acceptance criterion | Required automated evidence |
| --- | --- | --- |
| A1 | A worker that runs for a long time finishes normally and is never reported as timed out. | Unit: a worker whose execution outlasts any former limit returns `ok=True` with a `stop_reason` other than `timeout`. |
| A2 | Nothing accepts or exposes a time limit. | Unit: `SubagentWorker`, `SubagentPool` and `run_pool` have no `timeout_s` parameter; `SubagentTypeSpec` has no `max_turn_time_s`; `WorkerState` has no `timeout_s`; the `spawn_subagents` schema has no `timeout_s`. |
| A3 | The stuck-worker diagnostics are gone and the measurements remain. | Unit: pool diagnostics report `elapsed_s`, `wall_clock_s` and success rates, with no `stuck_workers` or `timeout_ratio`; the pool-completed event has no `stuck_workers`. |
| A4 | `pool_opened` reports no time limit. | Unit: neither the scroll nor the kernel event, pool-wide or per worker, has `timeout_s`. |
| A5 | A `pool_opened` event persisted with `timeout_s` still replays. | Unit: the stored kernel event reduces without error and leaves state unchanged; the stored scroll event still renders. |
| A6 | Callers that passed a limit work without it. | Integration: the spawn, resume, communication, workflow-phase and panel suites run with no `timeout_s` or `max_turn_time_s`. |
| A7 | The unrelated waits are unchanged. | The existing `collect_subagent_results(wait=true)`, `ask_parent`, provider timeout and turn watchdog tests pass untouched. |

## Automated evidence

| Criterion | Test coverage |
| --- | --- |
| A1, A2 | [Worker has no deadline](../../tests/unit/test_subagent_pool.py) |
| A2 | [Tool schema offers no time limit](../../tests/unit/test_subagent_pool.py) |
| A3 | [Pool diagnostics](../../tests/unit/test_subagent_pool.py) |
| A4 | [pool_opened carries no limit](../../tests/unit/test_subagent_pool.py) |
| A5 | [Stored events with `timeout_s` replay](../../tests/unit/test_subagent_tui.py) |
| A6 | [Tool execution](../../tests/integration/test_subagent_tool_execution.py), [workflow phases](../../tests/integration/test_workflow_phase_subagents.py), [panel](../../tests/integration/test_subagent_panel_agx08.py) |

## Documentation

`docs/guides/subagents.md`, `docs/guides/workflows.md`,
`docs/guides/configuration.md`, `skills/subagents/SKILL.md`,
`architecture/08-subagents-and-worktrees.md`, `README.md`, `llms.txt` and
`llms-full.txt` state that a worker has no time limit and no longer mention
`timeout_s`, `max_turn_time_s` or the one-hour default. The subagents guide's
section on concurrency is now "Concurrency and failure semantics".
SUBAGENT-19 no longer speaks of worker deadlines. SUBAGENT-21 is marked
superseded. `CHANGELOG.md` is left for the owner's single changelog change.

## Implementation sequence

1. Delete the worker deadline, the `timeout` result, the pool and tool
   parameters, `_validate_timeout_s`, `max_turn_time_s` and
   `DEFAULT_SUBAGENT_TIMEOUT_S`.
2. Delete the stuck-worker diagnostics and the event fields that carried a limit.
3. Fix every caller and test; add the replay test for an old `pool_opened`.
4. Update the documents above.

## Relation to other work

Continues the removal of the turn, tool-call, iteration and budget limits
([SUBAGENT-06](../SUBAGENT-06-pool-budgets-and-limits.md), now only admission
limits). Supersedes SUBAGENT-21, which cannot stand beside it. The branch
`feat/subagent-no-time-cap` implemented the same removal on an older base; this
PRD applies it on top of the SUBAGENT-21 merge, which also removes what
SUBAGENT-21 added.
