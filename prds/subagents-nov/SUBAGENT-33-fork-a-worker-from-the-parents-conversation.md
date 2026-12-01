---
title: "SUBAGENT-33: Fork a worker from the parent's conversation"
status: Implemented
version: 1.0.0
date: 2026-12-01
priority: P2
issue: "#60 (SUBAGENT-20 proposal E7, part 2; part 1 is SUBAGENT-32)"
related_prds:
  - SUBAGENT-12
  - SUBAGENT-15
  - SUBAGENT-20
  - SUBAGENT-23
  - SUBAGENT-27
  - SUBAGENT-32
---

# SUBAGENT-33 — Fork a worker from the parent's conversation

Part 2 of issue #60 (SUBAGENT-20, proposal E7). The owner approved the issue
(`should-implement`) and, on 2026-12-01, settled the open design question from
the issue thread: **a fork keeps the parent's full tool list and is not
narrowed at call time.** The earlier idea of leaving the parent's tool list in
place and refusing the extra calls when they are made is dropped.

## Problem

A worker starts from its task text alone (`SubagentWorker._execute` in
`subagents/pool.py` builds a role system prompt, a role-filtered tool list and an
empty `ShortTermMemory`; the guide says "the worker does not share the parent's
short-term message history"). When the parent has spent twenty turns reading a
codebase and then wants three parallel investigations, it must re-state in
`context` what it already knows, and each worker pays to rediscover it. Claude
Code, Codex and DeepSeek Harness let a child start from the parent's
conversation (SUBAGENT-20, E7).

The owner's question on the issue was whether a fork can use the provider's
input-token cache. It can, but only when the fork's request starts with the same
bytes as the parent's request: same model and request options, same tools in the
same order, same system text, same messages. Today a worker differs from the
parent at the very first of those (its own role prompt and a narrowed tool
list), so no worker reads the parent's cache entry (SUBAGENT-32 recorded this
limit). This PRD makes a fork *equal* to the parent in everything that precedes
the task, so it can.

## Scope

In scope: a `fork: true` option on a `spawn_subagents` task; capturing the
parent's last provider request; running a worker on exactly that prefix; the
refusals, the warm-up ordering of sibling forks, evidence, tests and documents.

Out of scope: forking at a point other than the current turn; copying the
parent's in-flight tool exchange; a different model, effort or provider for a
fork (it would not read the cache); sharing the parent's *live* memory with a
fork (a fork gets a copy and never writes back); a setting to switch forks off
(a fork is something the parent's model asks for explicitly, and a fresh worker
stays the default); the `[subagents]` role system, which is unchanged.

## Design

### The option

`_SpawnTaskInput` gains `fork: bool | None`. `type` becomes `str | None`
(required unless `fork` is true; the schema generator marks every key required,
so `_augment_type_schema` already repairs this list and gains `type` and `fork`).

```json
{"tasks": [
  {"fork": true, "task": "Check how the retry loop handles a 429", "id": "retry"},
  {"fork": true, "task": "Check how the usage ledger records a retry", "id": "ledger"}
]}
```

A task with `fork: true`:

- has no `type`; a `type` beside `fork` is refused (`fork_has_no_type`). It runs as
  the reserved role name `fork`: `SubagentTypeRegistry.get("fork")` answers
  `FORK_SPEC` in every registry, `names()` and `in` never list it (so the model's
  `type` enum does not show it) and `register` refuses it, so a plugin cannot
  shadow it;
- may carry `task`, `context`, `id` and `depends_on`, which behave as for any task;
- may not carry `workflow`, `params`, `model`, `effort` or `provider`
  (`fork_option_conflict`, naming the field). A different model, effort setting or
  provider changes the request prefix and would not read the cache, and a workflow
  worker has its own prompt;
- is admitted under the existing task, concurrency, depth and ancestry limits. A
  fork consumes a depth level like any worker.

### What a fork starts from

Every provider call of a turn goes through `AgentRunnerBase._transport.complete(
messages, model=..., system=..., tools=..., max_tokens=..., temperature=...,
request_options=...)`. That call is the one place where the exact prefix exists,
for every kind of turn (plain, workflow phase with a prompt contract, resumed,
compacted) and whatever the summary, MCP instructions, skills and project
instruction block contributed. A fork does not rebuild that prefix; it records it.

- `subagents/fork.py` adds `PrefixRecorder`, a transport wrapper that keeps a deep
  copy of the **most recent** request: messages, system string, tool names in
  order, model and request options. Recording keeps the message list as the
  runner passed it (no copy per request); `capture()` makes the deep copy a fork
  owns. `AgentTurnRunner` wraps the transport of its active runner with it; a
  worker wraps its own the same way, so a worker can fork too. The workers' own transport is the unwrapped parent transport, so a worker's
  requests are never recorded as the parent's.
- `ForkSource` pairs the recorder with the agent's tool map. At the moment
  `spawn_subagents` runs, `ForkSource.capture()` returns an immutable `ForkBase`:
  the recorded request and the callables for the recorded tool names, in order.
  If a recorded tool name is no longer in the agent's tool map (a tool-surface
  reload between the request and the call) the task is refused
  (`fork_unavailable`, naming the tool): the prefix can no longer be reproduced
  honestly. With no recorded request (not reachable from a real turn) it is
  refused the same way.

**The in-flight exchange is not copied.** The recorded request ends before the
parent's reply. The parent's assistant message that holds the `spawn_subagents`
call is not in it, and neither are its sibling tool calls, so no `tool_use`
without a `tool_result` can reach a fork. A test asserts it.

### How a fork runs

`SubagentWorker._execute` takes a fork branch when the task is a fork:

| Part of the request | A fork sends |
|---|---|
| model, `max_tokens`, `temperature`, `top_p`, `request_options` | the recorded values |
| system | the recorded string, byte for byte; no role prompt, policy section, nesting or communication notice, output contract or `[ADDITIONAL CONTEXT]` is appended |
| tools | the recorded names in the recorded order, bound to the parent's own callables |
| messages | the recorded messages, then **one new user message**: the fork directive, the task, the task's context |
| memory | the recorded messages restored into a fresh `ShortTermMemory` sized to the model's window, never trimmed below the copied history; the summary is empty because the recorded system string already carries it |

Everything task-specific therefore comes after the prefix, in the user message:
what a fork is, that it did not make the parent's last call and cannot see its
result, the nesting it has left (`nesting_notice`), the final-response contract
(`_FINAL_RESPONSE_CONTRACT`, and the long-output section when it can write), the
task and its context. That keeps the system string and the tool list identical
for every fork and for the parent.

With `execution.prompt_cache = true` (the default) the Anthropic transport marks
the system block, the last tool and the last content block of the conversation.
The parent's last request put a breakpoint on its last message block; the fork's
request has the same blocks up to that one and its own breakpoint one block later,
which is inside the provider's look-back window, so the copied history is billed
at the cache-read rate. Other transports ignore the marks; OpenAI caches long
prefixes on its own; Ollama does not. The saving is provider-dependent and this
PRD does not claim it for a provider that does not cache.

### A fork is the parent, not a narrower child

By the owner's decision the fork's tool list is the parent's, whole. It is still
the parent's *policy*, not a bypass of it:

- the fork's `SubagentExecutionPolicy` is the pool's inherited snapshot restricted
  by nothing (the fork role declares no `permissions`, `policy` or `capabilities`),
  so its mode, blocked capabilities, approval requirement and workspace scope are
  the parent's. Every tool call still passes the same `ToolCapabilityGate` and
  `ApprovalGate` the parent's calls pass, with approvals attributed to the fork on
  its panel row;
- so a fork can never do more than its parent can: *equal to the parent* satisfies
  "child scopes may only restrict their parent". Nothing narrows it at call time,
  and nothing in the prompt widens it;
- the parent's session-control tools (`collect_subagent_results`, `answer_subagent`
  and the like) are in the list because the list must match. They act on the
  *fork's own* pools: the fork rebinds `spawn_subagents` and its companion tools
  the way a nested worker's are rebound (fresh depth, ancestry, owner lineage,
  policy and workspace), and copies the parent's tool metadata onto the rebound
  tool so the provider schema is identical by construction. A fork cannot reach
  its parent's pools or workers' mail;
- a fork has no `ask_parent`, `send_parent_message` or `ask_peer`: those tools are
  not in the parent's list and adding a tool would change the prefix. Parent mail
  to a worker still reaches a fork between its tool calls (`MailBoundaryRunner`),
  and its final reply is its report, as for any worker;
- parallel forks that can change files each get their own git worktree
  (SUBAGENT-15): `_can_change_workspace` evaluates the fork role over the
  parent's delegable tools, which include the mutating tools.

### Several forks at once, and the cache write

A cache entry becomes readable only once the request that writes it has begun to
be answered. Siblings started at the same instant may each pay the full price.
When a pool holds more than one fork task, the pool starts the first fork's
first request, waits until the provider has begun to answer it (the stream is
open) or the request has failed, and only then releases the other forks. The wait
ends when that first request ends either way, and by itself after 30 seconds, so
one failed or slow fork cannot hold the others. It only helps the cache; it never
ends a worker, so it is not a worker time limit (SUBAGENT-31). Later attempts and retries do not wait. A single fork, a fork
mixed with ordinary workers and a pool of ordinary workers behave as today.

### Refusals

Each is a named `error_code` on the spawn result, raised before any worker, panel
row or ledger entry exists:

| Code | When |
|---|---|
| `fork_has_no_type` | `fork: true` with a `type` |
| `fork_option_conflict` | `fork: true` with `workflow`, `params`, `model`, `effort` or `provider` |
| `fork_unavailable` | no recorded request, or a recorded tool is no longer available |

A resumed pool compares tasks by fingerprint, which includes the role name; a
fork's is `fork`, so a fork and an ordinary worker with the same task text are
different tasks.

### Evidence and cost

A fork's result carries the ordinary evidence (tool calls, changed paths,
blocked calls, turns). Its ledger record already carries `cache_read_tokens` and
`cache_write_tokens` (`PoolUsage`), which is how an operator sees whether the
prefix was read from cache. Forks cost more than fresh workers on a provider that
does not cache, because the whole history is input to every fork; the tool's
description says so.

## Acceptance criteria and verification

| ID | Acceptance criterion | Required automated evidence |
|---|---|---|
| F1 | A fork's first provider request has the **same system string, tool names in the same order, model and request options** as the parent's last request. | Integration: scripted provider, compare captured requests. |
| F2 | The fork's messages are the parent's recorded messages followed by exactly one new user message; the parent's in-flight `spawn_subagents` call and its sibling calls are absent. | Integration: assert the message list and that no `tool_use` lacks a `tool_result`. |
| F3 | Two sibling forks send identical system strings and tool lists and differ only in the final message. | Integration. |
| F4 | A fork has the parent's tool list and no more: the tool names equal the parent's, a call to a tool the parent's policy blocks is refused, and an approval is asked for what the parent would be asked for. | Integration: blocked capability and approval. |
| F5 | A fork's `spawn_subagents` is rebound to its own depth: at the depth limit it refuses, below it the nested pool is one level deeper; its schema equals the parent's. | Integration; unit (schema equality). |
| F6 | `type` with `fork`, a workflow/model/effort/provider with `fork`, and a missing or stale recording are refused with the named codes before any worker exists. | Unit: tool. |
| F7 | `register` of a type named `fork` is refused. | Unit: registry. |
| F8 | With two or more forks, the second does not send its first request until the first's stream is open or its request failed; a failing first fork releases the others; a retry does not wait. | Unit/integration with a controllable transport. |
| F9 | A fork's final text, evidence and usage are reported as for any worker, and it can be stopped, retried and continued (SUBAGENT-27). | Integration. |
| F10 | A fresh worker (no `fork`) is unchanged: same system string, tools and messages as before this change. | Existing suites plus an equality assertion in the SUBAGENT-32 integration test. |
| F11 | The first-prompt module count does not rise. | `agenthicc.performance._run_tui_probe`; `subagents/fork.py` is imported on first use. |

## Automated evidence

| Criterion | Test coverage |
|---|---|
| F1, F2, F3 | [Provider-level behaviour](../../tests/integration/test_fork_worker.py): prefix equality, no open tool call, sibling forks |
| F4 | Same file: a fork writes with the parent's tools in Yolo, and in Safe mode the approval gate asks, naming the `fork` role, and denies |
| F5 | Same file: the fork's tool schemas equal the parent's whole; a pool started from a fork at the depth limit is refused |
| F6, F7 | [Unit](../../tests/unit/test_fork.py): each refusal code through the tool, the reserved name, the role declares no narrowing |
| F8 | [Pool level](../../tests/integration/test_fork_pool.py): the second fork sends nothing until the first is answered; a cancelled first fork releases the rest; unit tests for the gate and the stream wrapper |
| F9 | Same file: a finished fork continues on its own conversation, without a second directive |
| F10 | The existing subagent suites (1 022 tests), one schema assertion updated: `type` is no longer always required |
| F11 | `_run_tui_probe`: 384 modules on `origin/main` and 384 with this change, measured in the same environment |

## Documentation

`docs/guides/subagents.md` (the fork option, what it costs, cache behaviour, what
a fork cannot do), `architecture/08-subagents-and-worktrees.md`,
`architecture/05-agent-turn.md` (the recorder), `llms.txt`, `llms-full.txt`
(`ForkBase`, `ForkSource`, `PrefixRecorder`, `FORK_TYPE`), `prds/README.md`
(SUBAGENT-33 line) and the issue thread.

## Release note

- **New:** a `spawn_subagents` task may set `fork: true` to start a worker from the
  current conversation, with the parent's tools and instructions. A fresh worker
  is still the default.
- **Cost:** a fork reads the whole parent history on every request. On Anthropic,
  with prompt caching on (the default), that history is read from the provider's
  cache; elsewhere it is billed as input.
- **Not available to a fork:** `ask_parent`, `ask_peer` and a different model,
  effort or provider.

## Implementation sequence

1. `subagents/fork.py`: `FORK_TYPE`, `FORK_SPEC`, `PrefixRecorder`, `ForkBase`,
   `ForkSource`, the directive text; reserve the name in the registry.
2. `SubagentTask.fork`; the tool option, schema, refusals and fingerprint.
3. `AgentTurnRunner` and `SubagentWorker` wrap their transports and hand a
   `ForkSource` to the spawn tool they build.
4. `SubagentWorker._execute` fork branch; rebinding of the spawn tool.
5. The first-fork warm-up in the pool.
6. Tests, then the documents above.

## Relation to other work

Closes the second half of E7 and G2 (SUBAGENT-20). Builds on SUBAGENT-32 (the
instruction block is already inside the parent's system string, so a fork carries
it with no second copy), SUBAGENT-23 (nesting notice), SUBAGENT-27 (a fork's
conversation is kept like any worker's) and SUBAGENT-15 (worktrees for parallel
writers).
