---
title: "SUBAGENT-26: Show a pool's and a worker's token and cost total in the subagent panel"
status: In verification
version: 1.0.0
date: 2026-11-30
priority: P2
related_prds:
  - SUBAGENT-06
  - SUBAGENT-09
  - SUBAGENT-20
  - prd-157
---

# SUBAGENT-26 — A pool's token and cost total in the subagent panel

Implements proposal E5 of [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md)
(gap G14), tracked as GitHub issue #58, labelled `should-implement` by the owner.

## Problem

A parent that spawns five workers spends money on all five, and the panel that
shows them shows no spend. `docs/guides/subagents.md` said so in as many words:
the summary line "shows no cost or token total". The numbers already exist.
SUBAGENT-06 attributes every provider call of every worker to a ledger run id
that names its pool (`<parent run>:<pool>:subagent:<task>`), and the pool's tool
result and `SubagentPoolCompleted` event report the sum. The operator, who sees
the panel for the whole run, learns the figure only from the report after the
pool has finished, or from the session-wide status line that mixes the parent's
spend with the workers'.

Claude Code shows each agent's token usage and attributes usage to subagents
(SUBAGENT-20, section 3). This PRD closes the gap with a presentation-only
change.

## Current behavior and diagnosis

Source baseline is `8517ab0` on `main`.

1. **Spend is attributed, not shown.**
   [`subagents/usage.py`](../../src/agenthicc/subagents/usage.py) folds the
   ledger's completed records into a `PoolUsage` per pool (`pool_usage`) and per
   worker (`worker_usage`). `SubagentPool._with_usage` attaches them to
   `AggregatedResult.usage` and `SubagentResult.usage` once the pool finishes.
   Nothing reaches the published `SubagentPoolState`.
2. **The panel has a second, partial token meter.** `WorkerState.tokens` is
   accumulated by a `ModelCallComplete` handler inside each worker
   (`_WorkerProgress.usage`) and summed by `SubagentPoolState.tokens`. It is the
   input plus output of calls the worker saw complete. It counts the same calls
   as the ledger but is a second tally: it knows nothing of cache tokens or cost,
   and nothing of a call the ledger settles late. It is shown only on a worker row at 120 columns or
   wider, and nothing sums it into the summary line. The summary's width
   reduction already names `$` and ` tok` markers that no code produced.
3. **Cost can be unknown.** The ledger records `cost_usd=None` and
   `cost_status="unavailable"` for a call whose usage or price it cannot
   establish, and `PoolUsage` reports a pool with any such call as
   `unavailable` with `cost_usd` null. A total shown without that distinction
   would present an unknown spend as a small one.
4. **The ledger is the session's authority and exists only in the TUI session.**
   `UsageLedger.open` is called once, in `runners/tui_session.py`, and passed to
   the pool as `usage_ledger`; the pool treats it as optional. The panel exists
   only in that session.
5. **Presentation only.** The panel reads `SubagentPoolState`, an immutable
   snapshot the pool republishes on every change. Spend therefore has to be in
   the snapshot, put there by the pool when a call completes.

## Operator experience

- The summary line ends with the pool's tokens and cost, after its counts:

  ```text
  Subagents · 1 running · 4 done · 5.6k tok · ~$0.071
  ```

- At 120 columns or wider each worker row ends with that worker's elapsed time,
  tokens and cost. The focused panel (`Ctrl+O`) shows the same rows, a total on
  each earlier pool's header, and the worker's figures in its transcript header.
- Cost says where it came from: `$0.039` is reported by the provider, `~$0.039`
  is estimated from a price table, and `cost unknown` says that at least one
  completed call has no cost. An unknown cost is never shown as `$0`, and the
  known part of an incomplete sum is not shown as the total.
- A pool or worker with no completed call shows neither tokens nor cost. So does
  a pool in a session without a usage ledger. Nothing is shown as `0`.
- Figures count completed calls, across every attempt of a worker, so they rise
  when a call ends and never fall.
- A screen reader hears `3.1k tokens, cost $0.042` or `cost unknown` in plain
  mode.
- When the line does not fit, the cost is dropped first and then the tokens,
  before any failure, approval or stopped count. A dropped cost is left out, not
  replaced by a zero.

## Scope

In scope: the snapshot fields, the ledger refresh, the summary, worker rows,
earlier pools and the transcript header; docs, `llms-full.txt`, tests.

Out of scope, deliberately:

- **No limit and no warning.** Subagents have no budget of any kind (SUBAGENT-06,
  operator decisions of 2026-11-07 and 2026-11-22). The figure is information.
- **Provisional (streaming) spend.** `pool_usage` excludes calls still in
  flight to keep the total monotone and to avoid counting a reconciled call
  twice. The panel keeps that rule.
- **Pools of other sessions and the agents hub.** The hub's transcript rows show
  a session's pools from its journal; spend there is a separate surface.
- **A new meter, a price table or a cost estimate.** The panel shows what the
  ledger holds, including its `unavailable`.

## Proposed design

### 1. One tally: the ledger

`WorkerState.tokens`, `SubagentPoolState.tokens` and `_WorkerProgress.usage`
(with its `ModelCallComplete` handler) are deleted. Their replacement is a
`usage: PoolUsage` field on `WorkerState` and on `SubagentPoolState`. A caller
that read `worker.tokens` reads `worker.usage.total_tokens`. This is the
"replace, don't layer" rule: the panel has one source of tokens, and it is the
one the report uses.

`PoolUsage` gains `reported`, true when a completed call is behind it. An empty
`PoolUsage` is "nothing completed or no ledger", and surfaces show nothing for it.

### 2. One ledger pass

`subagents/usage.py` gains `pool_usage_breakdown(ledger, pool_id, task_ids)` and
`PoolUsageBreakdown`, which return the pool's and every named worker's
`PoolUsage` from a single pass over the ledger's records. Each figure equals
`pool_usage` and `worker_usage` for the same ledger. The pool refreshes the
snapshot on every completed call, so it does not read the ledger once per worker.

### 3. The pool refreshes its snapshot when the ledger completes a call

`SubagentPool` subscribes to the ledger's `subscribe_completed` for the time it
runs (`run`) or retries a worker (`retry_worker`), and unsubscribes in the same
`finally` that releases the pool from `_ACTIVE_POOLS`. On each completed call it
reads the breakdown and publishes a snapshot with the new worker and pool usage
when anything changed. Subscribing to the ledger, not to the worker's signal,
means the order in which lauren-ai runs the usage sink and the progress handler
does not matter, and a call the ledger settles after the worker has finished
(a cancelled call) still reaches the panel. `_with_usage` refreshes once more
before the final snapshot, so the published pool total equals
`AggregatedResult.usage` exactly.

### 4. Presentation

`tui/workspace/subagent_panel.py` formats the figures: `summary_line` appends the
pool's tokens and cost; `worker_line` appends the worker's; `cost(usage)` turns a
`PoolUsage` into `$0.039`, `~$0.039`, `cost unknown` or nothing, through the
existing `formatters.cost_label`. The width reduction drops the cost, then the
tokens. `overlays/subagents.py` adds the total to an earlier pool's header and
the worker's figures to its transcript header. An earlier pool reads its spend
from the ledger through `EarlierPool.with_usage(ledger)`, called by
`TUISession._show_subagents` on the event loop thread, because the ledger is
mutated there and `load_earlier` runs in a worker thread.

## Failure paths and their named reasons

| Case | What is shown |
| --- | --- |
| No ledger (headless, a test) | No tokens and no cost; `usage.reported` is false |
| A call with no known cost in the pool | `cost unknown` for that worker and the pool; tokens still shown |
| Estimated cost | `~$` prefix; `estimated cost` for a screen reader |
| Retry of a failed worker | The worker's figure adds the new attempt to the old; the subscription is released after the retry |
| Pool cancelled | The subscription is released in `run`'s `finally` |
| Narrow terminal | Cost is dropped, then tokens, never the failure or approval counts |

## Acceptance criteria and verification

| ID | Acceptance criterion | Automated evidence |
| --- | --- | --- |
| S1 | The summary shows the pool's tokens and cost, and a worker row shows the worker's. | [Summary and row rendering](../../tests/unit/test_subagent_usage_panel.py) |
| S2 | An unknown cost is shown as unknown, never as `$0`; an estimate is marked. | `test_an_unknown_cost_is_said_to_be_unknown_never_zero`, `test_an_estimated_cost_is_marked_as_an_estimate`, `test_an_unknown_cost_reaches_the_panel_as_unknown` (a pool whose worker has a call of unknown cost) |
| S3 | No completed call, and no ledger, show nothing rather than zero. | `test_a_pool_without_a_completed_call_shows_neither_tokens_nor_cost`, `test_a_pool_without_a_ledger_shows_no_spend` |
| S4 | The panel total equals the report's total, and rises as calls complete. | `test_the_published_snapshot_carries_the_pool_and_worker_spend`, [four gated workers](../../tests/integration/test_subagent_panel_agx08.py) |
| S5 | A retry adds its attempt; the ledger subscription never outlives the run or the retry. | `test_a_retried_worker_adds_its_second_attempt_and_the_ledger_is_released` |
| S6 | The breakdown equals `pool_usage` and `worker_usage`. | `test_the_breakdown_equals_the_per_pool_and_per_worker_totals` |
| S7 | Earlier pools show their total, with unknown cost said so. | `test_the_focused_panel_shows_an_earlier_pools_spend` and its unknown-cost and empty-ledger variants |
| S8 | Rows and the summary fit every width; the spend yields first. | `test_the_spend_never_overflows_any_width`, `test_a_narrow_summary_drops_the_spend_before_a_failure`, `test_the_panel_rows_fit_with_the_spend` |

Gates: `ruff check`, `ruff format --check`, `mypy src/agenthicc`, the type-audit
ratchet, `mkdocs build --strict`, `nox -s llms_check`, and the full unit and
integration directories.

## Implementation sequence

1. Add `PoolUsage.reported`, `PoolUsageBreakdown` and `pool_usage_breakdown`.
2. Replace `WorkerState.tokens` and `SubagentPoolState.tokens` with `usage`; delete
   `_WorkerProgress.usage` and its handler; add the ledger subscription and
   `_refresh_usage` to the pool.
3. Render the figures in the panel, the focused panel and the transcript header;
   read earlier pools' spend in `_show_subagents`.
4. Update `docs/guides/subagents.md`, `llms-full.txt` and this index; move the
   fixtures that built a worker with `tokens=` to `usage=`.

`grep -rnE "(worker|state|pool)\.tokens\b|tokens=" src/agenthicc/subagents src/agenthicc/tui/workspace`
finds no use of the removed field.
