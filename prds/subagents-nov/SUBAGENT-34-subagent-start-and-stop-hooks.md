---
title: "SUBAGENT-34: Subagent start and stop hooks"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P2
issue: "#63 (SUBAGENT-20 proposal E10)"
related_prds:
  - SUBAGENT-12
  - SUBAGENT-13
  - SUBAGENT-15
  - SUBAGENT-20
  - SUBAGENT-27
  - SUBAGENT-31
  - PRD-250
---

# SUBAGENT-34 — Subagent start and stop hooks

Implements enhancement **E10** of the SUBAGENT-20 study (gap G9), tracked by
GitHub issue #63, which carries the owner's `should-implement` label. The owner
answered the two open questions in the issue:

1. The stop hook may **accept with a note** as well as refuse.
2. Hooks run for **all** subagents, workflow ones included.

## Problem

A user cannot put a rule between a worker and its report. "Tests must pass
before an implementer reports" and "every worker starts knowing our module
layout" can only be written into the prompt, which the model may ignore, or
approximated by `completion_evidence`, which says *a* mutating call succeeded
and nothing about whether the change is good. Claude Code ships a
`SubagentStart` hook that adds context and a `SubagentStop` hook whose exit
code 2 prevents the subagent from stopping; Codex and Qoder ship the same pair
(SUBAGENT-20 §3 G9; claims about other products come from that study and were
not re-verified here).

## Current behaviour and diagnosis

Read from the code at `6b184ef`.

1. **There is no user hook surface for workers.** `tools/hooks.py` and
   `docs/guides/hooks.md` describe a compatibility layer over lauren-ai's
   `ToolHook`; the guide says new lifecycle semantics need the owner's
   approval and lists seven questions to answer first (entities and stages,
   ordering, reject/retry/mutate, timeout and isolation, trust, audit and
   replay, public API). This PRD answers them below. The owner's approval is
   issue #63.
2. **lauren-ai's contract cannot carry these two points, and no upstream
   change is needed.** `ToolHook` has three stages, `before_tool_call`,
   `after_tool_call` and `on_tool_error`, each bound to one tool call
   (`ToolCallContext` carries a tool name and its input). A worker's start and
   its completion are not tool calls. The runner's agent-level callbacks
   (`on_start`, `on_turn_complete`, `on_finish`) are observation only: their
   return value is ignored and an exception is swallowed with a warning, so
   neither can refuse a completion or fail a worker visibly. What a stop hook
   needs is not in the runner at all: it is the pool's own loop. A worker is
   one or more `runner.run()` calls over one `ShortTermMemory`
   ([pool.py](../../src/agenthicc/subagents/pool.py), `SubagentWorker._execute`);
   the clarification answer, the textual-tool-call correction and the empty
   final-answer turn are already further `runner.run()` calls on that memory.
   One more such call, decided by a hook, needs nothing from lauren-ai.
3. **Where a worker is about to complete is known.** After `_execute` returns
   its text, `_finalise` decides the outcome from observed evidence only
   (SUBAGENT-12): `_tool_calls`, `_successful_mutations`,
   `_successful_executions`, `_blocked_calls`, `_changed_paths` and, in a
   worktree, git's own changed paths (`_harvest`). Those are the facts a stop
   hook should receive.
4. **There is a discovery and trust path for subagent extensions.** A file
   under `~/.agenthicc/tools/` or `.agenthicc/tools/` can export
   `SUBAGENT_TYPES`; `plugins/discovery.py` imports it only if
   `plugins/trust.py` allows it (user root by location, any other file by a
   digest-bound record in `~/.agenthicc/trust.json`) and registers the types in
   the session's `SubagentTypeRegistry`. That registry is already carried to
   every pool, every nested pool, every workflow phase and the workflow worker
   runtime (`WorkflowConfig.subagent_registry`, `SessionContext.subagent_registry`),
   headless, background and detached sessions included.
5. **The no-nudge rule is about the runtime inventing a turn.** CLAUDE.md,
   "Changing subagents": "No hidden corrective nudge turn and no retry that
   papers over a weak worker." A turn a *user-written hook* asks for, shown in
   the transcript with its reason, counted, bounded and recorded, is not
   hidden and papers over nothing. The owner read the rule the same way in the
   issue discussion; the three conditions below come from that reading.
6. **Workers have no turn, token, time or cost limit** (SUBAGENT-31,
   `subagents/usage.py`). "Counted against the worker's turn limit" therefore
   means: the extra run's provider turns are added to the worker's `turns`
   (the evidence every result carries and the figure a future limit would be
   compared with), and the extra run is exactly one.

## Goals

1. **`SubagentStart`**: runs before an attempt's first turn and may add context
   to that turn.
2. **`SubagentStop`**: runs when a worker is about to complete, receives the
   runtime-observed evidence (never model prose) and answers *allow*, *allow
   with a note* or *refuse with a reason*. A refusal sends the worker back for
   exactly one more run.
3. **Visible, counted, bounded, recorded**, as the owner required:
   - *visible*: a transcript line names the hook, the decision and the reason,
     and the extra run's instruction is marked as hook-authored;
   - *counted*: the extra run's provider turns are in `SubagentResult.turns`
     and the usage ledger like any other turn;
   - *bounded*: one extra run per attempt; a second refusal does not loop;
   - *recorded*: a `SubagentEvent` (`hook_decided`) goes to the worker
     transcript and the kernel, so a replay shows it.
4. **Same trust as every other extension.** Project hooks are inert until the
   user trusts the file.
5. **Never silent.** A hook that crashes, times out or answers nonsense is
   reported with a named reason; nothing hangs.
6. **A hook can never widen a child's policy.**
7. Hooks run for every subagent: explorer to verifier, nested, workflow-phase
   and pinned-workflow workers, in foreground, background, headless and
   detached sessions.

## Non-goals

- **Shell-command, HTTP, prompt or agent hook types** (Qoder has them). A hook
  is a Python object in a trusted extension file; it can run a command itself.
  Other types are a later proposal and would need their own sandboxing story.
- **A hook on any other event** (`PreToolUse` and friends). Tool hooks stay
  lauren-ai's `ToolHook` contract; `docs/guides/hooks.md` still says not to
  build a second tool-hook engine, and this is not one.
- **Hot reload.** Hooks load at session start with the other extensions, as
  `SUBAGENT_TYPES` do.
- **A hook that changes the task, the tool surface, the model or the policy.**
  A hook returns text only (see "Policy").
- **Changing the existing recovery turns** (textual tool call, empty final
  answer). They are older, runtime-initiated and out of scope; this PRD adds no
  new runtime-initiated turn.

## Design

### 1. The contract: `agenthicc.subagents.hooks`

A `SubagentHook` subclass, with two async methods whose defaults do nothing:

```python
class SubagentHook:
    name: str                          # unique; identifies the hook in records
    agent_types: tuple[str, ...] = ()  # matcher: fnmatch patterns on the role; () = all
    timeout_s: float = 30.0            # per call, 0 < t <= 600
    fail_closed: bool = False          # what a crash, timeout or malformed answer does

    async def on_subagent_start(self, ctx: SubagentHookContext) -> StartDecision: ...
    async def on_subagent_stop(self, ctx: SubagentHookContext) -> StopDecision: ...
```

Decisions use factory constructors, as lauren-ai's hook decisions do:
`StartDecision.proceed()` / `StartDecision.add_context(text)`;
`StopDecision.allow()` / `.note(text)` / `.refuse(reason)`.

`SubagentHookContext` is a frozen dataclass: `event` (`"start"` or `"stop"`),
`pool_id`, `worker_id`, `label`, `agent_type`, `attempt`, `depth`, `task` (the
task text), `workflow` (the pinned workflow's name, or `""`), `workspace` (the
directory the worker's tools act in: its own git worktree when it has one, which
is where a test-running hook must run) and `evidence` (`None` at start).
`StopEvidence` is a frozen dataclass of what the runtime observed:
`tool_calls`, `changed_paths`, `blocked_calls`, `turns`,
`successful_mutations`, `successful_executions`, `completion_evidence` (the
type's rule: `mutation`, `action` or `none`), `has_success_evidence` and
`extra_run_used`. It has **no** model text, so a hook cannot be steered by what
the worker claims.

Registration validates: a non-empty `name` of letters, digits, `.`, `_`, `-`;
both methods are coroutine functions; `agent_types` strings; `timeout_s` in
range. A hook that fails validation is rejected with a message naming it; the
rest of its file still loads.

### 2. Configuration and trust

A hook is declared in the extension files agenthicc already loads:

```python
# ~/.agenthicc/tools/hooks.py  or  <project>/.agenthicc/tools/hooks.py
from agenthicc.subagents import SubagentHook, StopDecision

class TestsMustPass(SubagentHook):
    name = "tests-must-pass"
    agent_types = ("implementer",)
    async def on_subagent_stop(self, ctx):
        ...
        return StopDecision.refuse("pytest tests/unit fails: ...")

SUBAGENT_HOOKS = [TestsMustPass()]
```

- **Discovery and trust are the tool plugin's.** `plugins/discovery.py` reads
  `SUBAGENT_HOOKS` beside `SUBAGENT_TYPES` and registers them with
  `SubagentTypeRegistry.register_hook`. The file is imported only when
  `ExtensionTrust` permits it (kind `tool`): user-global files by location,
  project files only after `agenthicc trust add`, and an edit voids the record.
  An untrusted project hook file is skipped and reported exactly as an
  untrusted tool file is. No second discovery convention is added.
- **Precedence and order.** User-global files load first, then the project's
  (each directory in filename order), and a file's list in its own order.
  Registration order is execution order. A hook whose `name` is already
  registered replaces it in place, so a project hook overrides a user hook of
  the same name.
- **One operator switch**: `[subagents] hooks = true` (default). `false`
  removes every hook for the session and is the answer for a CI run that must
  not execute extension hooks.
- **Hooks run with the user's permissions.** They are trusted extension code,
  like a tool plugin, and are not confined by `WorkspaceView`. This is why the
  trust rule above matters.

### 3. Start

For each attempt (first attempt, retry, continuation), before the first
provider turn, every matching hook's `on_subagent_start` runs in order. Each
`add_context` text is bounded to 4,000 characters and the total to 8,000
(`START_CONTEXT_LIMIT`, `START_CONTEXT_TOTAL_LIMIT`); a cut text says how much
was dropped. The accepted text is appended to the attempt's first message as

```
[Context from subagent start hook "<name>", written by your operator's hook, not by the parent agent]
<text>
[End of hook context]
```

It is visible (a `hook_decided` transcript line carries the text and the hook's
name) and marked as hook-authored. A pinned workflow worker has no first model
message; the same block is appended to the workflow run's intent beside
"Worker context".

### 4. Stop

When a worker's run has ended with a final answer (not on a cancellation, an
exception, an output-token cut-off or a model that only wrote a tool call as
text: those are not completions and keep their existing named outcomes), every
matching hook's `on_subagent_stop` runs in order with the evidence. The first
*refuse* ends the pass; *note* texts accumulate.

| Decision | Effect |
|---|---|
| `allow` | Nothing. Recorded. |
| `note(text)` | The note is kept in `SubagentResult.hook_notes` and shown in the evidence footer the parent reads, with the hook's name. The worker's own text is not edited. |
| `refuse(reason)` | First refusal of the attempt: the worker gets **one extra run** on its own memory, with a message that names the hook, gives the reason, and says it is the only extra run. The extra run's provider turns are added to `turns`. Afterwards all hooks run once more. |

A refusal after the extra run is recorded as `refuse_not_honoured`, added to
`hook_notes` ("still refused after its extra run: ..."), and the worker
completes with its runtime-observed outcome. It does not loop, and it does not
turn a worker that the evidence rule passes into a failure: the parent sees the
refusal in the footer and decides. If the extra run ends with no text, the
earlier final text stands.

A pinned workflow worker has no conversation to send back (a workflow run owns
its phases, receipts and publication; `retry_subagent` is the tool that runs it
again). Its stop hooks run after the run; allow and note work, and a refusal is
recorded as `refuse_not_honoured` with the same footer note. This is the one
place the owner's "all subagents" has a narrower effect, and it is recorded
rather than silent.

### 5. Failure behaviour

A hook call is bounded by `timeout_s` and any exception is caught. Three named
reasons, each recorded as a `hook_decided` event with the reason in `text`:

| Reason | Cause |
|---|---|
| `hook_timeout` | The call exceeded `timeout_s`. The hook's task is cancelled. |
| `hook_error` | The call raised. The exception's type and a bounded, redacted message. |
| `hook_malformed` | It returned something other than the method's decision type. |

Default is **fail open**: a start hook adds no context; a stop hook allows,
and the result gets the note `stop hook "<name>" failed (hook_timeout): the
completion was not checked`. A hook with `fail_closed = True` fails the worker
instead: `error_code` and `stop_reason` are `start_hook_failed` or
`stop_hook_failed`, the error says which hook and why, and the worker's partial
text is kept. Fail open is the default because a start hook can only add
context and a stop hook's refusal is already bounded; a user who relies on a hook
as a gate opts in to fail closed.

Cancellation (a stop request, a parent cancel) is never swallowed: it ends the
hook call and the worker as it would end any other await.

### 6. Policy

A hook receives data and returns text. It is handed no policy object, tool
list, approval service or workspace policy, and its decisions have no field that
could carry one. The extra run and the start context are user-role text in the
worker's own conversation: they run under the worker's existing
`SubagentExecutionPolicy`, tool surface, approvals and capability gate, so a
hook that says "write the file" to a worker whose policy blocks writes gets a
`blocked_by_mode` refusal like any prompt would. Hooks attached to a pool's
workers are the session's registry, so a child can never run a hook the session
does not have, and a nested worker's hooks are the parent session's.

### 7. Events and replay

`SubagentEventKind.HOOK_DECIDED` is a new row in `LIFECYCLE_TABLE`:
kernel projection `SubagentHookDecided` (schema version 1, projection-only like
the other `Subagent*` events), transcript kind `hook_decided`, no scroll
projection and no panel status. Fields: `hook`, `hook_event` (`start` or
`stop`), `decision` (`context`, `allow`, `note`, `refuse`,
`refuse_not_honoured`, `failed_open`, `failed_closed`) and a display-safe,
redacted and bounded `text` that reads as a sentence. The worker's transcript is
what `replay_pool` merges, so a replay shows the same lines; the overlay renders
them with their own glyph. The panel's activity line names the hook while a
refusal's extra run is running.

### 8. Nested, background and headless runs

The registry is the session's and is what every pool already receives, so a
nested worker, a background pool, a headless session and a detached session run
the same hooks with `ctx.depth` telling them apart. A hook cannot prompt the
user, which is the right shape for headless runs; the timeout is what keeps a
hook from stalling one.

### 9. Answers to the hook questions in `docs/guides/hooks.md`

| Question | Answer |
|---|---|
| Entities and stages | A subagent worker attempt; start and stop. |
| Sync or async, ordering | Async, one at a time, in registration order. |
| Reject, retry, mutate or observe | Start adds context; stop allows, notes or refuses once. Nothing mutates policy or tools. |
| Timeout and isolation | `timeout_s` per call, errors caught, three named reasons, fail open unless `fail_closed`. |
| Trust | The tool plugin's `ExtensionTrust`, kind `tool`. |
| Audit and replay | `hook_decided` in the transcript and kernel; notes in the result footer. |
| Public API | `SubagentHook`, `SubagentHookContext`, `StopEvidence`, `StartDecision`, `StopDecision`. |

## Failure behaviour (summary)

| Situation | Result |
|---|---|
| Hook raises, times out or returns the wrong type | Named reason recorded; fail open (default) or the worker fails `start_hook_failed` / `stop_hook_failed`. |
| Refuses, extra run succeeds | One `refuse` and one `allow` line, `turns` includes the extra run. |
| Refuses twice | `refuse` then `refuse_not_honoured`; the worker completes; the footer says so. |
| Extra run is stopped or cancelled | The worker ends as any stopped worker does; no further hook call. |
| Worker would fail anyway (`missing_mutation`) | The hook still sees `has_success_evidence=False`; the runtime adds no turn of its own. |
| Pinned workflow worker is refused | Recorded `refuse_not_honoured`; footer note; use `retry_subagent` to run it again. |
| Hooks disabled (`subagents.hooks = false`) or none registered | Behaviour is exactly as before; no context object is built. |

## Acceptance criteria and evidence

| ID | Criterion | Test |
|---|---|---|
| C1 | Decision types, validation and the matcher (role patterns, all when empty). | `tests/unit/test_subagent_hooks.py` |
| C2 | Registry order, replace-by-name, copy and `replace_with` keep hooks; a file's `SUBAGENT_HOOKS` registers; an invalid hook is named and skipped. | `test_subagent_hooks.py` |
| C3 | An untrusted project hook file is not imported; a trusted one registers. | `test_an_untrusted_project_hook_file_is_never_imported` |
| C4 | Start context reaches the first request, bounded and marked hook-authored, with a transcript line. | `tests/unit/test_subagent_hook_worker.py` |
| C5 | Stop receives runtime evidence and no prose; allow and note behave as specified; the note reaches the footer. | `test_subagent_hook_worker.py` |
| C6 | A refusal gives exactly one extra run on the same memory, visible, counted in `turns`, recorded; a second refusal does not loop. | `test_subagent_hook_worker.py`, `tests/integration/test_subagent_hooks.py` |
| C7 | Crash, timeout and malformed answers: named reason, fail open and fail closed; no hang. | `test_subagent_hook_worker.py`, `test_subagent_hooks.py` |
| C8 | The event is in `LIFECYCLE_TABLE`, the kernel contract and the transcript, and `replay_pool` shows it. | `test_subagent_hook_worker.py`, `test_subagent_pool.py::test_an_event_without_a_version_argument_stays_valid`, `test_kernel_event_contract.py`, `tests/integration/test_subagent_hooks.py::test_a_replay_of_the_pool_shows_the_refusal` |
| C9 | A hook cannot widen policy: a refusal that asks a read-only worker to write is blocked by the policy. | `test_a_hook_cannot_widen_a_workers_policy` |
| C10 | A workflow-phase worker runs its hooks (real workflow, scripted provider); a pinned workflow worker records a refusal it cannot honour. | `test_a_workflow_phase_worker_runs_its_start_and_stop_hooks`, `test_a_pinned_workflow_worker_gets_start_context_and_records_an_unhonourable_refusal` |
| C11 | A retry and a continuation each run start and stop once. | `test_subagent_hook_worker.py` |
| C12 | `subagents.hooks = false` removes the hooks; the setting round-trips. | `test_subagent_hooks.py` |
| C13 | The hook module is not imported by `pool`, `discovery`, `types` or `config`; it loads only when a hook is registered or a worker runs with hooks. | checked by import (`'agenthicc.subagents.hooks' in sys.modules` is false after importing them) |

## Documentation

`docs/guides/hooks.md` (new section, and the "Proposed future hook contract"
list now points here), `docs/guides/subagents.md`, `docs/guides/configuration.md`
and the `config show` template for `subagents.hooks`,
`architecture/08-subagents-and-worktrees.md`, `docs/reference/kernel.md` for the
new projection event, and `llms-full.txt` for the new public symbols.

## Risks

- **A hook that always refuses costs one extra run per worker.** Bounded by
  design; the footer and the transcript show it.
- **A hook is code with the user's permissions.** Same exposure as a tool
  plugin; same trust gate. A project hook is inert until trusted.
- **A fail-open stop hook can let a bad result through.** The result says the
  completion was not checked; `fail_closed` exists for gates.
- **The kernel projection event grows the event log** by at most two lines per
  matched hook per attempt.
- **Workers are no longer fully runtime-decided when a hook refuses.** That is
  the feature; the evidence rule still decides success, and a refusal changes
  only whether the worker gets one more run.

## Upstream

None. lauren-ai's `ToolHook` is not extended and the runner is not changed; see
diagnosis 2.
