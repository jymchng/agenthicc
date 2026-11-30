---
title: "PRD-279: Close the Gaps in Workflow and Turn Resumability"
status: Implemented (core)
version: 1.0.0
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

## 8. Implementation record

Shipped as 1.0.0. Gap G1 was not implemented here; everything else was. Two
things the study did not know are recorded first, because they change section 1.

### 8.1 What building it found

- **`parallel_code_plan` could not be resumed.** Section 1.2 says all eleven
  built-ins resume. On `main` (7820429) one did not. Its context subclasses
  `CodePlanContext`, and the framework encoded any `CodePlanContext` as the
  base type before asking the workflow's codec. Measured on an export of
  `main`: a run killed in `plan` was offered for resume and `resume()` raised
  `TypeError: parallel_code_plan resume requires ParallelCodePlanContext`; a run
  killed in `decompose` was refused with `checkpoint_phase_mismatch`. The new
  per-workflow test failed on it first, which is what the test is for.
- **A live orphan cannot always be told apart from a stranger.** Offering to stop
  a process by a pid read from disk is safe only with proof that it is the same
  process. That proof is the process start identity, which terminals did not
  record. They do now. Where there is no proof, the orphan is announced and
  never signalled.

### 8.2 What shipped, and where

| Gap | Piece | Where |
|---|---|---|
| G6 | One test, parametrised over `builtin_workflow_descriptors()`, that runs steps 1 to 4 of section 3.2 for all eleven built-ins; a second test fails when a built-in has no first-phase script | `tests/integration/test_builtin_workflow_resume_prd279.py` |
| G6 | The test, and the write-failure tests, are in the gate | `workflow_recovery` in `noxfile.py` |
| G6 | A subclass of a framework context is encoded by its workflow's codec | `context_to_payload` in `workflows/checkpoint.py` |
| G6 | `parallel_code_plan` checkpoints name the phase a resume enters; `current_phase` on its context; `COMPLETE` recorded at the end | `workflows/parallel_code_plan/runner.py`, `definition.py` |
| G2 | The pause write is tried twice; on failure the handle goes back to the checkpoint on disk and the run is `paused`; `checkpoint_diagnostic` | `WorkflowRunHandle.finalize_failure`, `_return_to_saved_checkpoint` in `runners/workflow_handle.py` |
| G2 | A failed write no longer clears `checkpoint_supported`; a successful save sets it and clears the diagnostic | `persist_checkpoint`, `save_checkpoint` |
| G2 | The note beside the checkpoint names its revision and is marked `resumable` | `save_recovery_error`, `_validate_recovery_payload` in `runners/workflow_checkpoint_store.py` |
| G2 | Such a run stays recoverable and carries the sentence | `WorkflowRecoveryCoordinator.inspect`, `rehydrate`, `WorkflowRecoveryRecord.checkpoint_diagnostic` in `runners/workflow_recovery.py` |
| G2 | A durable error row in the transcript, once per failure; the startup notice repeats the sentence | `TUISession._announce_unsaved_workflow_state`, `_restore_paused_workflow` in `runners/tui_session.py` |
| G4 | The start identity of a terminal's process; `orphan_liveness`; `TerminalManager.stop_orphan` | `background/terminals.py` |
| G4 | An orphan's notice says what became of its process and what may be done | `_orphan_guidance`, `terminal_notice` in `subagents/delivery.py` |
| G4 | `stop_terminal` stops a verified orphan and reports `orphan` and `message` | `StopTerminalTool` in `tools/exec/__init__.py` |
| G4 | An orphan stays pending until the agent has been told, across restarts | `TerminalManager.unannounced_finished`, `_terminal_results` |
| G4 | One notice for an interrupted pool, naming finished and unfinished workers; it acknowledges every worker of the pool | `interrupted_pool_notice`, `_interrupted_pools`, `_worker_results` in `subagents/delivery.py` |
| G4 | The phase gate's refusal names a pool a restart interrupted (`interrupted_pools`) | `PhasePoolGate.decide` in `subagents/phase.py` |
| G3 | `phase_progress` on the checkpoint; `phase_counter`, `set_phase_counter` on the handle | `workflows/checkpoint.py`, `runners/workflow_handle.py` |
| G3 | The table of what resume restores, restarts and does not restore | `docs/guides/workflows.md` ("What a resume restores"), `architecture/07-workflows.md` |

Also updated: `docs/guides/command-execution.md`, `docs/guides/subagents.md`,
`architecture/08-subagents-and-worktrees.md`,
`architecture/11-background-sessions-and-terminals.md`, `llms-full.txt`,
`CHANGELOG.md`.

### 8.3 Acceptance criteria

| # | State | Evidence |
|---|---|---|
| 1 | Not here | Delivered by PRD-276's branch |
| 2 | Met | The parametrised test, in the gate. A built-in added to the registry is run without a new test; `test_every_builtin_scripts_its_first_phase` fails until its first phase is scripted |
| 3 | Met | `tests/unit/test_checkpoint_write_failure_prd279.py`, including the session's own Esc pause path (`TUISession._finalize_workflow_pause`) |
| 4 | Met | `test_a_live_orphan_is_announced_once_with_its_pid_and_can_be_stopped`, with a real process |
| 5 | Met | `test_finished_results_stay_collectable_and_nothing_runs_again`; `test_a5_reopen_phase_with_durable_pools_without_relaunch[live]` fails if any worker is started |
| 6 | Met | The same integration test, `live` seam, on a real session: the resumed phase's first request contains the notice, and its early transition is refused with the interrupted pool named |
| 7 | Met | The guide section |
| 8 | Met | The existing schema-1 and schema-2 recovery tests pass unchanged. A checkpoint with no counters has no `phase_progress` key, so its bytes and hash are what they were |

### 8.4 Tests

- `tests/integration/test_builtin_workflow_resume_prd279.py`: 12 tests.
- `tests/unit/test_checkpoint_write_failure_prd279.py`: 11.
- `tests/unit/test_orphaned_terminals_prd279.py`: 9, with real subprocesses.
- `tests/unit/test_interrupted_pool_notice_prd279.py`: 5.
- `tests/unit/test_phase_progress_prd279.py`: 16.
- Changed to the new behaviour: two tests in `test_workflow_error_recovery.py`
  that asserted a failed write ends the run; one each in
  `test_subagent_resume.py`, `test_terminal_completion_notices.py`,
  `test_parallel_code_plan_runner_coverage.py` and
  `test_parallel_workflow_registry.py`; the `live` seam of
  `test_workflow_phase_subagents.py`; fake handles in `test_running_rows.py`.

Mutations, each applied alone and caught by the named test:

| Mutation | Failing test |
|---|---|
| `CodePlanRunner.resume` resets the state to `PLAN` | `test_builtin_workflow_resumes_from_its_checkpoint[code_plan]` |
| `CreateToolsRunner.resume` calls `run(context.intent)` | the same test, `[create_tools]` |
| `_return_to_saved_checkpoint` returns `None` (the old behaviour) | 7 of the 11 write-failure tests |
| `orphan_liveness` trusts any live pid | `test_a_pid_without_a_recorded_identity_is_never_signalled`, `test_a_reused_pid_is_not_the_orphan` |
| No pool notice for an interrupted pool | 3 of the 5 pool tests |
| Counters kept when the phase changes | `test_counters_end_with_the_phase_that_recorded_them` |

### 8.5 Differences from the proposal

- **The codec rule (3.1) is not in this change.** See 8.6.
- **The per-workflow test (3.2) has no exemption.** Every built-in reaches its
  second phase without a browser, so none runs "from a constructed context".
  The scripted model stands in for `_run_agent_turn`, the one function every
  built-in calls for a provider request. It calls the workflow's real
  transition tools and then stops the run by raising a `BaseException`, as a
  killed process would. The provider loop, tool hooks and approvals are not
  part of this test. Step 4 compares the checkpoint's topology with the one the
  plugin resolves from the saved context, because `reconstruct_site` and
  `ui_ux_pro_max` run a profile-filtered subset of their declared phases.
- **"PRD-274's event" (3.3) is a separate row.** PRD-274 is not merged. The
  diagnostic is its own durable `error` event, written by the handle's
  listener, with the ID `workflow-checkpoint-unsaved:<run>:<error revision>`.
  When both are merged a run that pauses this way shows two rows.
- **`phase_progress` (3.5) is on the checkpoint, not on the context.** A
  context is a plugin's own type with its own codec; a mapping on it would
  need a change to all eleven codecs, `goal_flow`'s among them. On the
  checkpoint envelope every runner gets it for nothing. It is written by
  `set_phase_counter`, at once, and not by the phase-boundary helper: a
  boundary is where the counters end, so the helper's `update_phase` clears
  them.
- **Stopping a live orphan (3.4) needs proof of identity.** The proposal offers
  "stop it, or leave it". The stop goes through the existing `stop_terminal`
  tool, with its existing approval, and only for a process whose start identity
  matches the one recorded at launch.
- **An interrupted pool (3.4) is one notice, not one per worker.** It replaces
  the per-worker "was interrupted when the session stopped" notices for such a
  pool. A foreground pool outside a phase gets no notice: its turn is resumed,
  and the repeated `spawn_subagents` call returns the pool's `interrupted`
  result, as before.
- **An orphan is announced until the agent has been told.** `main` announced
  only orphans made by the current process start, so a session that restarted
  twice before a turn ran never heard about the first one.
- **`checkpoint_supported` changed meaning, not shape.** It is now false only
  after a failure that found neither a way to save the run nor an earlier
  checkpoint. Its readers were not changed.

### 8.6 Not shipped

| Item | State |
|---|---|
| G1, section 3.1, criterion 1: a workflow with a custom context and no working codec pair is a hard validation failure | Delivered by PRD-276's branch, not here. `create_workflow/validation.py` was not touched |
| A failed completion checkpoint still clears `checkpoint_supported` (G2, last sentence) | Not changed. It is set in `TUISession._finalize_returned_workflow`, which another unmerged branch edits. The run has finished there, so no resume is lost; a later successful save sets the flag again |
| `goal_flow`'s attempt count in `phase_progress` | Not done. PRD-275 decides it, and `goal_flow` was not to be edited. No built-in uses a phase counter yet |
| Stopping a live orphan where no start identity exists | Not possible by design. This is every orphan recorded before this change, and every orphan on a platform where `process_identity` returns nothing (it reads `/proc` on POSIX, so macOS and the BSDs). Such an orphan is announced with its pid as `unverified` and is never signalled |
| The two refusals in `runners/tui_session.py` for a paused run whose `checkpoint_supported` is false (`custom_context_codec_missing`, "does not support safe checkpoints") | Left in place. No code path produces that state after this change: the flag is now cleared only together with `failed` or `complete` |
| The diagnostic in the `/workflow resume` picker's rows | Not done. It is in the transcript row, the startup notice and the headless result's `error` |
| `parallel_code_plan` checkpoints written before this change | Still not resumable, as on `main`; they hold a base `CodePlanContext` |
| `CLAUDE.md` and `AGENTS.md`, which describe the `workflow_recovery` gate in one line each | Not edited: this change was made by an agent, and an agent's task cannot authorize edits to agent instruction files. Both lines are still true and do not mention the new tests |

### 8.7 Not verified

- The whole unit, integration and e2e suites and `nox -s coverage` were not run
  for this change. The tests listed in 8.4 were, with every existing test file
  that names a changed symbol.
- The orphan tests restart the terminal manager, not the process: a new
  `TerminalManager` reads the registry an earlier one wrote. The orphan itself
  is a real, separate process. No test restarts a whole session with a live
  orphan.
- Headless and background workers. A headless run takes the same
  `finalize_failure` path and reports `last_error`, which contains the
  diagnostic, but no test asserts it. Phase-owned pools exist only where a
  session has a phase host, which is the interactive session.
- The Windows branch of `stop_orphan`.
- Browser session state across a resume. The guide's row is from reading
  `BrowserSessionManager.checkpoint_payload` and `restore_checkpoint`.
- No resume was driven by hand in a live terminal.
- One existing test was not seen passing on the final tree:
  `tests/integration/test_subagent_wake.py::test_a6_process_death_at_delivery_seams_reopens_without_waking[terminal]`.
  It, and in some runs the `message` seam, failed with `TimeoutError` on the
  test's 8-second wait for a child process to print `ready`, in the run of the
  changed-symbol set and when re-run alone six times. The host's load average
  was between 7 and 47. The child alone took 6.8 to 11.8 seconds on this branch
  and 7.6 to 16.4 seconds on an export of `main`, measured in turn. The wait
  comes before anything this change touches, and all three seams passed in an
  earlier run of the same set, before the last edits to terminal and notice
  code. The other two seams passed on the final tree.
