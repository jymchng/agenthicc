---
title: "PRD-279: Close the Gaps in Workflow and Turn Resumability"
status: Proposed
version: 0.1.0
created: 2026-11-29
scope: "what is and is not restored when a workflow run or a direct agent turn is resumed, the proof that each built-in workflow resumes, and what happens to background terminals and subagent pools across a resume"
related_prds:
  - PRD-129 # Durable journal and turn resume
  - PRD-156 # Workflow checkpoints
  - PRD-170 # Reliable workflow resume and durable recovery
  - PRD-173 # Recoverable workflow errors and failure checkpoints
  - PRD-274 # Say why a workflow stopped
  - PRD-275 # goal_flow attempt policy
  - PRD-276 # One validation mode, advisory
tags:
  - workflows
  - resume
  - checkpoints
---

# PRD-279 — Resumability gaps

## 1. The claim, checked

> All workflows are currently resumable.

For the built-ins this holds, with gaps. Read in code on `main`; no resume was
run for this study.

### 1.1 Two resume mechanisms

| | Direct agent turn | Named workflow |
|---|---|---|
| What the status line calls it | "workflow default" | The workflow's name |
| Is it a workflow? | No. No plugin named `default` is registered; it is a plain agent turn | Yes |
| Durable record | The conversation journal (`memory/journal.py`) | A checkpoint per run (`runners/workflow_checkpoint_store.py`) |
| Resumed when | Automatically on `--resume` or `--continue`, if the journal shows a turn that started and never completed (`RunCoordinator.detect_incomplete_turn`) | On `/workflow resume`, or when recovery offers the run |
| What is replayed | The user message is re-submitted; tools that already completed are replayed from a ledger, not repeated | The runner's `resume(context)` re-enters the saved phase |
| Not resumed | A turn the user cancelled or that failed: it is recorded as aborted | A run whose checkpoint is unsupported or invalid |

So the default path is resumable, by the journal, after a process death.

### 1.2 Built-in workflows

All eleven built-ins define `resume()`. Ten define their own checkpoint codec;
`code_plan`, and declarative workflows run by the generic runner, are encoded by
the framework (`workflows/checkpoint.py`).

## 2. Gaps

### G1. A workflow without a codec is not resumable, and soon nothing will stop one being published

`WorkflowPlugin.checkpoint_context_to_payload` returns `None` by default,
documented as "a fail-closed default for unsupported third-party contexts, not a
declaration that the workflow is resumable". A custom runner with its own
context that does not override both codec hooks cannot resume.

Today `create_workflow`'s validator rejects such a package. PRD-276 makes
contract findings warnings. Without a change, an authored workflow could then
be published non-resumable, and the owner's statement would stop being true for
generated workflows.

### G2. A failed checkpoint write ends resumability for the run

In `WorkflowRunHandle.finalize_failure`, if saving the checkpoint raises, the
handle sets `checkpoint_supported = False` and the run becomes `failed`, not
`paused`. One storage error at the wrong moment turns a recoverable run into an
unrecoverable one. The same flag is cleared on a checkpoint validation error
and on a failed completion checkpoint.

### G3. Resume restarts the phase, and in-phase state is not saved

A workflow re-enters the saved phase from its beginning. Counters that live in
local variables are lost: `goal_flow`'s attempt loop starts again at five
(PRD-275). Whether that is right depends on the counter; it is nowhere stated.

### G4. Work outside the conversation is not restored

| Thing | On resume | Source |
|---|---|---|
| Background terminal | Its record is marked `orphaned`; the process is not reattached, and may still be running | `TerminalManager._recover_stale_records` |
| Subagent pool that was running | Marked interrupted; not re-run | `journal.recover_interrupted_subagent_pools`; guide: "does not automatically rerun interrupted work" |
| Turn started by a notice (wake turn) | Aborted, not resumed; the notice is delivered again | `_build_session_context`, `interrupted_subagent_wake` |

A resumed phase that had started a build in the background, or was waiting on a
pool, continues without that work and is told so only through the orphan or
interrupted notice.

### G5. A paused run can go unnoticed

PRD-274: when a phase runs out of attempts the run is paused and resumable, but
the only sign is a two-second notice that blames the provider.

### G6. Resumability is proven for some built-ins and assumed for others

Test files that exercise `resume()`, the codec or `/workflow resume`, per
workflow:

| Workflow | Files |
|---|---|
| `code_plan` | 15 |
| `goal_flow`, `reconstruct_site` | 10 each |
| `create_workflow` | 9 |
| `make_book` | 6 |
| `create_tools` | 3 |
| `copy_website`, `ui_ux_pro_max`, `parallel_code_plan` | 2 each |
| `create_skills`, `site_imitate` | 1 each |

The CI gate `nox -s workflow_recovery` runs generic recovery tests and one
end-to-end case. It does not resume each built-in.

## 3. Proposal

### 3.1 The codec is part of "loadable" (closes G1)

Add one row to PRD-276's list of hard failures:

> A workflow with a custom runner context and no working checkpoint codec pair
> (encode, then decode, returns an equal context).

Reason: PRD-276's rule is "a package that cannot be loaded is not published".
A workflow that cannot be resumed cannot be loaded *again* after any
interruption, and the owner's requirement is that all workflows are resumable.
This is the one contract check that stays a failure. Every other contract
finding remains a warning, as decided.

A declarative workflow with no custom context needs no codec and is unaffected.

### 3.2 A resume test for every built-in (closes G6)

One parametrised test over the registry's built-in descriptors, so a new
built-in is covered without anyone remembering to add a test. For each
workflow:

1. Start a run with a scripted model and stop it after the first phase boundary.
2. Round-trip the context through the workflow's codec and compare.
3. Build a fresh runner, call `resume()` with the decoded context, and assert it
   re-enters the saved phase and does not start a new run.
4. Assert the topology resolved from the checkpoint equals the plugin's.

It joins the `workflow_recovery` gate. A workflow that genuinely cannot be
driven by a scripted model in step 1 (one that needs a live browser) runs steps
2 to 4 from a constructed context, and the test names it so the exception is
visible.

### 3.3 A checkpoint write failure keeps the run recoverable (closes G2)

When saving fails while pausing:

- Retry the write once.
- If it still fails, keep the last good checkpoint as the resume point, mark the
  run `paused` with a recorded diagnostic ("the latest state could not be
  saved; resuming continues from phase X as of <time>"), and say so in the
  transcript (PRD-274's event).
- Only a run with no good checkpoint at all becomes `failed`.

`checkpoint_supported` stops being a one-way switch flipped by a transient
error.

### 3.4 Terminals and pools on resume (closes G4)

The rule: resume never silently drops work, and never silently repeats it.

| Thing | Proposed behaviour |
|---|---|
| Orphaned terminal whose process is gone | Announced once to the resumed turn as today, with its last recorded output |
| Orphaned terminal whose process is still alive | Announced with its pid and what it was. The agent is offered two actions: stop it, or leave it. No reattachment: agenthicc does not adopt a process it no longer owns (the existing safety rule), and this PRD does not change that |
| Interrupted subagent pool | Announced once with which workers finished and which did not. Finished workers' results stay collectable. The agent decides whether to spawn the unfinished tasks again; nothing is re-run automatically |
| Phase that was waiting on a pool it owns | On resume, the phase is told the pool was interrupted before it is allowed to transition, so it cannot proceed as if the results existed |

The last row is the important one for workflows: a phase-owned pool is part of
the phase's contract (`subagents/phase.py`), so resume must put the phase back
in a state where the missing results are visible.

### 3.5 Say what resume restores (closes G3)

Two parts:

- **Document it.** One table in `docs/guides/workflows.md` and
  `architecture/07-workflows.md`: restored (context, phase, conversation,
  completed tool results), restarted (the current phase's turn, in-phase
  counters), not restored (terminals, running pools, browser sessions).
- **Give runners a place for counters that should survive.** A small
  `phase_progress` mapping on the checkpointed context, written at the phase
  boundary helper, for the cases where restarting a counter is wrong. Whether
  `goal_flow`'s attempt count belongs there is PRD-275's decision.

## 4. Acceptance criteria

1. `create_workflow` refuses to publish a workflow with a custom context whose
   codec does not round-trip, and names the reason.
2. A parametrised test resumes every built-in workflow and runs in the
   `workflow_recovery` gate; adding a built-in without resume support fails it.
3. A simulated checkpoint write failure during a pause leaves the run `paused`
   and resumable from the previous checkpoint, with the diagnostic shown.
4. After a restart with a live orphaned terminal, the resumed turn is told once,
   with the pid, and can stop it.
5. After a restart with an interrupted pool, finished results are collectable,
   unfinished tasks are named, and nothing is re-run without a tool call.
6. A phase that owned an interrupted pool cannot transition on resume without
   being told.
7. The guide states what resume restores, restarts and does not restore.
8. Existing checkpoints still resume.

## 5. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Codec as a hard failure in PRD-276 | Hard failure; or warning like the rest | Hard failure. It is what makes "all workflows are resumable" true for generated ones |
| Live orphaned terminals | Announce and offer stop; or stop them automatically at resume | Announce and offer. Killing a process by a pid read from disk is what the current rule forbids |
| Interrupted pools | Never auto re-run; or re-run unfinished tasks | Never. A worker may have half-applied changes |
| In-phase counters | Restart (today); or persist via `phase_progress` | Offer the mapping; decide per counter |

## 6. Risks

| Risk | Mitigation |
|---|---|
| The per-workflow resume test is slow or needs a browser | Steps 2 to 4 need no model; step 1 is skipped by name where it cannot run |
| Resuming from an older checkpoint after a write failure repeats work | The diagnostic says which phase and time; completed tools in the journal are still replayed, not repeated |
| More notices at resume | One per terminal and per pool, through the existing notice path with its cap |

## 7. Not verified

- No resume was executed for this study; every statement in sections 1 and 2 is
  from reading the code and the guide.
- Browser session state across a resume was not examined.
- Whether headless and background workers handle G2 and G4 the same way as the
  interactive session.
- The test-file counts in G6 are a text search; they show where coverage is
  thin, not exactly what each test asserts.
