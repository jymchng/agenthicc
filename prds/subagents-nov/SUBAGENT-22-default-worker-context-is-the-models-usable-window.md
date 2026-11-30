---
title: "SUBAGENT-22: A worker's default context is the model's usable window"
status: In verification
version: 1.0.0
date: 2026-11-30
priority: P2
related_prds:
  - prd-124
  - prd-136
  - SUBAGENT-20
---

# SUBAGENT-22 — A worker's default context is the model's usable window

Implements proposal E3 of [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md),
tracked as [issue #56](https://github.com/jymchng/agenthicc/issues/56), which
the owner labelled `should-implement`.

## Problem

A worker's short-term memory is 8,000 tokens unless its role or
`subagents.default_context` sets more. The main agent's live window is the
model's usable window (200,000 tokens for most models, 1,000,000 for some). A
worker that reads a few large files or runs a few long commands overflows 8,000
tokens within a handful of turns, and lauren-ai's sliding window then drops the
oldest messages, including the files it just read. The worker re-reads, loops or
reports on evidence it no longer holds. The number is also a leftover: it
predates the per-model windows of PRD-136 and sits in two places that must
agree.

## Current behavior and diagnosis

Baseline is `8517ab0` (`origin/main`).

1. [`SubagentWorker.__init__`](../../src/agenthicc/subagents/pool.py) computes
   `requested_context = spec.context or default_context or 8_000` and clamps it
   to the worker model's window (`_worker_context_window`). The result sizes
   `ShortTermMemory(max_tokens=...)` and `AgentConfig.memory_window_tokens`; the
   window itself feeds `AgentConfig.context_window`, lauren-ai's hard pre-send
   guard.
2. [`spawn_subagents`](../../src/agenthicc/subagents/tool.py) repeats the same
   expression to build the routing policy that is hashed into the resume
   fingerprint, so a changed budget invalidates cached results. Two copies of
   one decision, with the literal in both.
3. The main session derives its live window with
   `ExecutionSettings.effective_usable_budget`: window, less the completion
   reservation, less `max(4_000, window // 25)` head-room. Workers have the
   inputs for the same figure: the model's window and the reply they may write
   (`_worker_output_tokens`, already equal to the main agent's).
4. Agenthicc owns proactive compaction for the main session
   (`runners/agent_turn.py`), deliberately turning lauren-ai's own summariser
   off so one typed, journaled path handles persistence failures. A worker's
   memory is not journaled by that path.

## Scope

In scope: the default budget of a worker's memory; the one place that computes
it; the operator-facing text that says 8,000.

Out of scope: compacting a worker's history (see Left out); per-worker token
budgets (E8); changing a role's explicit `context:` or the operator's
`subagents.default_context`, which keep winning.

## Proposed design

1. One function, `_worker_memory_tokens(spec, default_context=, context_window=,
   execution_settings=)` in `subagents/pool.py`, decides the budget. Order: the
   role's `context`, else `subagents.default_context`, each clamped to
   `1 .. context_window`; else the model's usable window.
2. The usable window is `usable_context_budget(window, max_output_tokens)`, a
   new function in `config.py` holding the formula that
   `ExecutionSettings.effective_usable_budget` already inlined; that method now
   calls it, so the session and a worker share one definition. The reply
   allowance is `_worker_output_tokens(execution_settings)`.
3. The worker constructor and the tool's routing policy both call the helper;
   the literal `8_000` is deleted from both. A model with an unknown window uses
   lauren-ai's default window (200,000), as the main session already does.
4. `SubagentSettings.default_context = None` now documents "the model's usable
   window". No new setting, no sentinel value.
5. Documents that said "8,000 tokens" or "legacy default" say the new rule.

Replaced, not layered: no `legacy_context` flag and no switch back to 8,000; an
operator who wants a small worker sets `default_context`.

## Left out, with the reason

Issue #56 asks for the larger window "with compaction". This PRD does not add
worker compaction. Agenthicc deliberately disables lauren-ai's summariser
(`summarize_at=None`) so a summary and its persistence share one typed path;
turning it on for workers would add a second, unjournaled summarisation call per
worker, outside the usage and transcript accounting that SUBAGENT-09 built for
worker calls. That belongs with E8 (worker budgets) where the spend can be
bounded. Until then the unchanged behaviour at the limit applies, only much
later: the oldest messages leave the window and lauren-ai's pre-send guard
truncates a request that still would not fit. A worker needs 160,000 or more
tokens of history before it sees what every worker saw at 8,000.

## Failure behavior and risk

- Cost: a long worker's later provider calls carry far more input than before.
  Prompt caching applies as for the main agent. An operator caps it with
  `subagents.default_context` or a role's `context:`.
- A worker model whose window is smaller than the reply allowance plus
  head-room gets a budget of 1, as the main session would; that is a
  configuration the main session cannot use either.
- A resume fingerprint changes for every cached pool whose routing relied on the
  default, because the recorded `context` moves from 8,000 to the usable window.
  Those pools run again once, which is the intended invalidation for a
  routing change.

## Acceptance criteria and verification

| ID | Acceptance criterion | Required automated evidence |
| --- | --- | --- |
| A1 | With no role or operator budget a worker's memory and `memory_window_tokens` equal the model's usable window. | Unit: a default worker on the library window gets 159,232; on a configured 1,000,000-token model with a 64,000-token reply it gets 896,000. |
| A2 | That figure is the main session's formula. | Unit: it equals `ExecutionSettings.effective_usable_budget()`; `usable_context_budget` is tested at its floor and minimum. |
| A3 | A role's `context` beats `default_context`, which beats the default; explicit budgets clamp to the model window. | Unit: 3,000 / 6,000 / 50,000 on a 10,000-token model. |
| A4 | The resume fingerprint records the budget the worker will get. | Same helper at both call sites; the tool-level routing tests keep passing, and a grep finds no `8_000` in the subagent package. |
| A5 | No document names 8,000 as the default. | `grep` over `docs/ skills/ llms*.txt src/` for the old default. |

## Automated evidence

| Criterion | Test coverage |
| --- | --- |
| A1, A3 | [Worker routing tests](../../tests/unit/test_subagent_pool.py) |
| A2 | [Usable budget formula](../../tests/unit/test_model_context_budget.py) |

## Implementation sequence

1. Extract `usable_context_budget` in `config.py`.
2. Add `_worker_memory_tokens`; use it in the worker and the tool.
3. Tests; update the configuration template, guides, skill and `llms-full.txt`.
