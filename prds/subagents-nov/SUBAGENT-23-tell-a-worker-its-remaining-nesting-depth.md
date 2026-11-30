---
title: "SUBAGENT-23: Tell a worker how much nesting depth it has left"
status: In verification
version: 1.0.0
date: 2026-11-30
priority: P3
related_prds:
  - prd-124
  - SUBAGENT-11
  - SUBAGENT-20
---

# SUBAGENT-23 — Tell a worker how much nesting depth it has left

Implements proposal E4 of [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md),
tracked as [issue #57](https://github.com/jymchng/agenthicc/issues/57), which
the owner labelled `should-implement`.

## Problem

A worker is never told whether it may start further subagents. At the default
`subagents.max_depth = 1` the `spawn_subagents` tool is simply absent from its
tool list, so a worker that would like to fan out finds out by looking for a
tool that is not there, or by narrating a plan it cannot carry out. Where nesting
is enabled (`max_depth > 1`) the worker has no notion of how many levels are
left, so it cannot decide whether to delegate a whole subtree (which may itself
delegate) or to finish the leaf itself. The refusal the pool gives at the cap
states the current depth and the limit but not what that means for the caller.

## Current behavior and diagnosis

Baseline is `8517ab0` (`origin/main`).

1. The top-level pool is depth 1. A worker's `depth` is its pool's depth;
   `max_depth` comes from `SubagentSettings`
   ([governance](../../docs/guides/subagents.md#depth-and-fan-out-governance)).
2. `SubagentWorker._nested_spawn_tools` builds a fresh `spawn_subagents` for the
   worker only when `depth < max_depth`, the role's tool scope allows it and the
   role has the read capability. Otherwise it returns nothing.
3. `SubagentWorker._execute` assembles the worker's system prompt from the role
   prompt, the policy section, the worktree section, the communication section
   and the result contract. None of them mentions depth.
4. The tool refuses a pool whose depth exceeds `max_depth` with `Subagent depth
   limit exceeded: current depth N, limit M. Increase subagents.max_depth to
   allow nested pools.`; `SubagentPool.__init__` repeats the check for a direct
   caller. Neither says that no levels remain.

## Owner's comment on the issue, and how this PRD reads it

The owner commented on #57: "Subagents can spawn more agents but at the SAME
level and NOT in increasing depth." That is not how the runtime is built today:
a worker's pool is one level deeper than the worker (`depth + 1`), bounded by
`max_depth`, with per-depth limits and tiers. This PRD does not change the depth
model. It states the model that exists, truthfully, so that the notice is right
whichever way the owner decides. If the owner wants flat delegation (a worker's
spawns as siblings at its own level), that is a separate change to
`governance.py`, the pool's depth and ancestry arguments and the depth tiers; the
notice would then say "no further nesting", which the text below already says at
`remaining = 0`. The question is recorded in the implementation report.

## Scope

In scope: a depth notice in every worker's system prompt; the remaining depth in
the two refusals at the cap.

Out of scope: changing how depth is counted or limited; a notice for the parent
agent (the main agent is depth 0 and has `max_depth` levels, which its tool
description already implies); any new setting.

## Proposed design

1. `_nesting_section(depth, max_depth, can_spawn)` in `subagents/pool.py`
   renders a `## NESTING DEPTH` section appended to every worker's system prompt
   after the policy section. `remaining = max_depth - depth` (never negative).
   Three statements, chosen from facts the runtime already computed:
   - the worker was given `spawn_subagents`: "You are a subagent at depth D of at
     most M. You have R nesting level(s) left. spawn_subagents is available: a
     pool you start runs at depth D+1 and its workers have R-1 left; when a pool's
     workers have 0 left they cannot start subagents."
   - `remaining == 0`: "You are a subagent at depth D of at most M. You have 0
     nesting levels left: you cannot start subagents and spawn_subagents is not
     available to you. Do the work with your own tools."
   - `remaining > 0` but the tool was not given (the role or mode withholds it):
     the same facts and "spawn_subagents is not available to you in this role".
2. `_execute` builds the nested spawn tools before the prompt and passes
   `can_spawn = bool(nested)`, so the notice reflects what the worker really has,
   not what the configuration could allow.
3. The two refusals at the cap, in `tool.py` and in `SubagentPool.__init__`, add
   "Remaining nesting levels: 0." to the existing message. The structured result
   of the tool refusal is unchanged; the facts already in it (`depth`,
   `parent_pool_id`) stay.

Replaced, not layered: one section builder, used by every worker, including
workflow workers, which share `SubagentWorker._execute`.

## Failure behavior

- A worker that tries `spawn_subagents` at the cap is refused as before, now
  with the remaining count; it was told in its prompt beforehand.
- The notice is advisory text; the governing checks (tool visibility and the
  pool's own depth check) are unchanged and still enforce the limit.
- Workers' prompts grow by about 60 to 90 tokens.

## Acceptance criteria and verification

| ID | Acceptance criterion | Required automated evidence |
| --- | --- | --- |
| A1 | At the default depth limit a worker's prompt says it has 0 levels left and cannot spawn. | Unit: a worker at depth 1 of 1 has the section with `0 nesting levels left` and no `spawn_subagents` tool. |
| A2 | Where nesting is enabled and the tool is offered, the prompt states the remaining levels. | Unit: depth 1 of 3 and depth 2 of 3, each with the tool offered, state 2 and 1 left. |
| A3 | A role or mode that withholds the tool is told so rather than promised it. | Unit: a role without `spawn_subagents` at depth 1 of 3 states that it is not available. |
| A4 | The refusal at the cap names the remaining levels. | Unit: the tool refusal and the pool constructor error both contain `Remaining nesting levels: 0`. |
| A5 | Depth enforcement is unchanged. | The existing depth tests keep passing. |

## Automated evidence

| Criterion | Test coverage |
| --- | --- |
| A1 to A3 | [Worker routing tests](../../tests/unit/test_subagent_pool.py) |
| A4, A5 | [Depth governance tests](../../tests/unit/test_subagent_pool.py) |

## Implementation sequence

1. Add `_nesting_section`; build the nested tools before the prompt.
2. Extend the two refusals.
3. Tests, the subagent guide, skill and `llms-full.txt`.
