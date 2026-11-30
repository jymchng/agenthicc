---
title: "SUBAGENT-27: Continue a finished worker with its history"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P1
related_prds:
  - SUBAGENT-11
  - SUBAGENT-12
  - SUBAGENT-15
  - SUBAGENT-19
  - SUBAGENT-20
  - COMM-03
---

# SUBAGENT-27 — Continue a finished worker with its history

Implements enhancement **E6** of the [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md)
study (gap G1), tracked by GitHub issue #59, which carries the owner's
`should-implement` label.

## Problem

A worker that has finished cannot be given a follow-up. The only way to act on
what it produced is `retry_subagent`, and that is for a *failed or cancelled*
worker and starts a fresh attempt from the task text. A reviewer finds three
problems in an implementer's change; the parent can only spawn a new
implementer, which must read the same files again and has none of the first
one's reasoning. Claude Code resumes an agent by id with its full history,
Codex has `resume_agent` and `followup_task`, Grok has `resume_from`, and
DeepSeek Harness cold-resumes an inactive agent on a message (SUBAGENT-20 §3 G1;
the statements about other products come from that study and were not
re-verified here).

## Current behaviour and diagnosis

Read from the code at `8517ab0`.

1. **The conversation is thrown away.** `SubagentWorker._execute` builds a
   `ShortTermMemory` as a local variable
   ([pool.py](../../src/agenthicc/subagents/pool.py)). When `_execute` returns,
   nothing refers to it. A worker's provider messages exist only for the run.
2. **A retry is deliberately fresh.** `SubagentPool.retry_worker` builds a new
   worker with `_make_worker` and runs it through the pool's own attempt
   runner, `_bounded`. The new worker starts from `task_description`. A retry is
   refused for a worker that succeeded
   (`retry_refusal`).
3. **A finished pool stays reachable, bounded.** `PoolContinuationRegistry`
   keeps every running pool and the `MAX_FINISHED_POOL_HANDLES = 32` most recent
   finished ones; a handle owns the `SubagentPool`, and the pool owns its
   worker objects ([communication.py](../../src/agenthicc/subagents/communication.py)).
   A pool dropped from the registry is still readable through
   `collect_subagent_results`, from the journal.
4. **The transcript is not the conversation.** `subagents/transcripts.py`
   writes per-worker JSON lines for people: redacted, text cut to 4,000
   characters, a file bounded to 2 MiB by dropping its oldest events. It holds
   no tool-call/result pairing and cannot be fed back to a provider. SUBAGENT-20
   calls rehydrating memory "the hard part"; the finding here is that it need
   not be rebuilt from the transcript at all, because the worker object that
   owned the memory is still alive in a held pool.
5. **Mail does not reach a finished pool.** `retry_worker` swaps the pool's
   broker for `AgentMessageBroker.for_retry`, a fresh single-worker broker, and
   closes it afterwards; the original broker closed with the pool.
   `send_subagent_message` therefore cannot reach a finished worker, and is not
   the route for a follow-up.
6. **There is no turn limit to inherit.** Workers run with
   `max_turns=_UNBOUNDED_TURNS`; the operator decisions of 2026-11-07 and
   2026-11-22 (`subagents/usage.py`) are that a worker has no turn, token, time
   or cost limit. What does bind a worker is the pool's admission (active-pool
   limit, bounded concurrency), its usage ledger run, its `turns` evidence, and
   the policy snapshot that can only narrow.
7. **A retry leaves `collect_subagent_results` stale.** A finished pool's
   collect payload is read from the pool task's first return value. After a
   retry that value still shows the old result. A continuation would hit the
   same defect: the parent would be told the worker's old answer.

## Goals

1. `continue_subagent(pool_id, worker_id, message)`: the worker resumes with its
   own conversation and runs another attempt with `message` as its next
   instruction. It works after success, failure or a stop.
2. A continued worker is not a loophole. It runs under the pool's policy
   narrowed by the continuing agent's *current* policy; it counts against
   admission, the ledger and the worker's turns; its evidence is its own; and it
   is visible in the panel, the worker transcript and the kernel events.
3. How long a worker stays continuable is stated, and the tool says so when it
   refuses (issue #59: the tool must name `MAX_FINISHED_POOL_HANDLES`).
4. Replace, do not layer: the retry and the continuation share one attempt
   runner, and a later reader of a finished pool sees the latest results.

## Non-goals

- **Cross-process continuation.** A session that restarted, or a pool dropped
  from the 32 most recent finished ones, cannot be continued. The conversation
  is in-process state; persisting provider messages (which hold tool output and
  file content that the transcript redacts) is a separate durability decision.
  The tool refuses with `pool_not_held` and says why.
- **A non-blocking continuation.** Like `retry_subagent`, the call waits for the
  attempt. A background continuation with a finish notice is a follow-up.
- **Continuing a running worker.** That is `send_subagent_message`, which
  delivers mail at a tool boundary.
- **Continuing a pinned workflow worker.** Its contract is a workflow run, its
  receipts and published artifacts; `retry_subagent` is the tool for those.
- **Fork** (a worker that starts from the *parent's* conversation, E7), a TUI
  key for continuing, and concurrent continuations of two workers of one pool.
- **A live parent route for `ask_parent` during a continuation.** The parent is
  waiting on the tool call and the retry broker has no handle in the registry,
  exactly as for a retry; the worker's question times out and it carries on.

## Design

### 1. Keep the conversation

`SubagentWorker._execute` captures its memory into a frozen `WorkerHistory`
(messages, summary, cumulative turns) in a `finally`, so a stopped or failed
worker keeps it too. Capture first calls `ShortTermMemory.trim_to_fit` with the
worker's own memory window: the history a finished pool holds is what the
worker's next request would have carried anyway, so retention is bounded by
`context` (default 8,000 tokens) per worker, not by the size of its tool
output. `SubagentWorker.history` exposes it; `None` means the worker never
reached its conversation (a refused model, an unusable tool surface).

### 2. A continuation is an attempt built like a retry

`SubagentPool.continue_worker(worker_id, message, *, policy)` and
`retry_worker` both call one `_run_new_attempt`. It bumps the lifecycle attempt
and keeps the previous result in `previous_attempts`, builds the worker with
`_make_worker`, runs it through the pool's attempt runner (`_bounded`: the same
semaphore, stop handling, journal record, kernel events, transcript and
`attempt` numbering), and republishes the pool's aggregate. The only
differences are the task text, which is `message`, and
`worker.resume(history)`, which restores a copy of the history into the new
worker's memory before its first request and calls `ensure_valid()`, closing
any tool call a stopped worker left without a result.

The request the provider receives is the system prompt for the role (rebuilt,
as for any attempt), then the earlier messages, then `message` as the next user
turn.

### 3. The rules a continuation keeps

| Rule | How |
|---|---|
| Policy only narrows | `_make_worker` takes the pool's snapshot, as for the first attempt and a retry, and the type's own policy narrows it. `continue_subagent` also passes the caller's *current* policy (`scoped_selection().policy`); the pool applies `restrict_by`, which only adds blocks. A parent that switched to Plan after spawning does not hand write to its worker; one that gained capabilities does not widen it. |
| Counts against limits | The attempt goes through `_bounded`, so it takes a slot of the pool's concurrency semaphore. `continue_refusal` applies the active-pool limit, as a retry does. `turns` is cumulative across the worker's life (`WorkerHistory.turns`), which is what a turn limit would be compared with; the ledger run id is the worker's, so `SubagentResult.usage` adds up across attempts. |
| Evidence is per attempt | `tool_calls`, `changed_paths` and `blocked_calls` describe this attempt. A mutating role that only talks in a continuation fails `missing_mutation`, with no hidden extra turn. |
| Isolation follows the first attempt | `_isolate_attempt` is the retry's rule (SUBAGENT-24): a worker that ran in a git worktree is continued in a new worktree cut from a snapshot of the parent's current state, applied back like any worker's, whatever the pool's size now; a worker that shared the workspace keeps sharing it. It runs before any state changes, so a refusal changes nothing. |
| Visible | `WorkerLifecycle.continued` is true for the attempt; the worker transcript records `attempt_started` ("attempt N: continues its conversation") and the follow-up as that attempt's `prompt`; the kernel `worker_started` and the scroll `worker_done` payloads carry `continued: true` and the attempt number; the parent's own transcript has the tool call and its result. |

### 4. The tool

`continue_subagent(pool_id, worker_id, message)` is a parent control tool beside
`retry_subagent`, in scope only for the pools its caller may reach (lineage and
phase owner, exactly as `retry_subagent`). `message` must be a non-empty string
of at most 16 KB. The result carries `ok`, `attempt`, `continued`, `results`,
`evidence` (the same evidence footer a spawn digest shows), `error`,
`error_code` and `stop_reason`.

A refusal has a stable `error_code`:

| `error_code` | Meaning |
|---|---|
| `pool_not_held` | The pool is recorded in this conversation's journal but no longer held: it is not among the `MAX_FINISHED_POOL_HANDLES` (32) most recent finished pools, or the session restarted. The reason states both limits. |
| `pool_running` | The pool is still running (or another continuation or retry of it is). |
| `unknown_worker` | No such worker in the pool. |
| `worker_not_finished` | The worker is pending, running, waiting or being stopped. |
| `workflow_worker` | A pinned workflow worker; retry it. |
| `no_history` | The worker never ran its conversation (drained before start, refused model, unusable surface). |
| `active_pool_limit` | A continuation reactivates its pool and would exceed `subagents.max_active_pools`. |
| `isolation_unavailable` | The worker had a worktree and a new one could not be made; nothing changed. |

A pool id that is neither held nor in the journal is the existing "unknown
subagent pool for this session" error, so a pool of another conversation
learns nothing.

### 5. Collect shows the latest result

`SubagentPool.aggregate` is the pool's latest aggregate: set when the pool
finishes and replaced after each retry or continuation. A finished pool's
`collect_subagent_results` payload reads it instead of the task's first return
value, so the parent is never told a worker's superseded answer. This fixes the
same staleness after `retry_subagent`.

## Failure behaviour

| Situation | Result |
|---|---|
| Continuation fails (provider error, timeout, stop) | The attempt is a failed attempt like any other, with its own journal record; the worker's history, including this attempt's messages, is kept and the worker can be continued or retried again. |
| Parent turn cancelled during the call | As for a retry: the attempt is told to stop with `parent_cancelled` and its partial text is salvaged. |
| The worker was stopped mid tool call | `ensure_valid()` closes the dangling call with an explicit error result before the next request. |
| Policy narrowed so the role cannot do its job | The attempt fails with the existing named reason (for example "implementer needs a file-changing tool but the Plan policy blocks it") and writes nothing. |
| Retry after a continuation | A retry builds a fresh worker from the task text, as before, and clears `continued`. |

## Acceptance criteria and evidence

| ID | Criterion | Test |
|---|---|---|
| C1 | The continued worker's request carries its task, its own earlier answer and the follow-up, in order, and a second continuation carries both rounds. | `test_a_continued_worker_resumes_its_own_conversation` |
| C2 | A continuation is a counted attempt: attempt number, previous attempt kept, cumulative `turns`, `continued`, `attempt_started`/`prompt`/`finished` transcript lines. | `test_a_continuation_is_a_counted_visible_attempt` |
| C3 | The pool policy is narrowed by the caller's current policy and never widened. | `test_a_continued_worker_runs_under_the_pool_policy_narrowed_by_the_parents` |
| C4 | Through the real tool, a worker whose parent switched from Yolo to Plan cannot write when continued (the test fails without the `current_policy` argument). | `test_a_worker_continued_after_the_parent_lost_write_cannot_write` |
| C5 | A mutating role that only narrates a continuation fails `missing_mutation` and no extra turn runs. | `test_a_mutating_role_that_only_talks_when_continued_fails_with_a_named_reason` |
| C6 | Each refusal has its code and changes nothing. | `test_refusals_carry_a_stable_code_and_change_nothing`, `test_a_worker_that_never_ran_has_no_conversation_to_continue`, `test_a_running_pool_cannot_be_continued` |
| C7 | A pool dropped past 32 finished pools answers `pool_not_held` naming the limit and the restart; an unknown pool is the existing error; an empty message is refused. | `test_a_pool_no_longer_held_says_how_long_a_worker_stays_continuable` |
| C8 | A file-changing worker continued under `isolation = "worktree"` runs in a worktree, applies back, and leaves no worktree behind. | `test_a_continued_file_changing_worker_gets_a_worktree_and_applies_back` |
| C9 | A stopped worker's dangling tool call is closed before its history is resumed. | `test_a_stopped_worker_history_is_healed_before_it_is_resumed` |
| C10 | A retry after a continuation starts from the task again. | `test_a_retry_after_a_continuation_starts_from_the_task_again` |
| C11 | `collect_subagent_results` after a continuation shows the continued result, not the first. | `test_a_continued_worker_resumes_its_own_conversation` |

All in `tests/unit/test_subagent_continue.py`.

## Documentation

`docs/guides/subagents.md` (tool table and "Controlling pools from the model"),
`architecture/08-subagents-and-worktrees.md` (pool rules), and `llms-full.txt`
(`SubagentPool`, `WorkerLifecycle`, `WorkerHistory`, `ContinuationRefusal`,
`continue_subagent`).

## Risks

- **Memory held by finished pools.** Each worker of each of up to 32 finished
  pools now holds its trimmed history (about the worker's context window of
  text). The bound is the existing handle cap; a pool released from the registry
  releases its workers' histories with it.
- **A follow-up on a long-finished worker sees a stale workspace.** The
  conversation records what the worker saw then. Files may have changed since;
  the worker re-reads as any agent would. The parent should say what changed.
- **Same-pool concurrency.** While one continuation or retry of a pool runs, the
  pool is active and a second is refused with `pool_running`.
