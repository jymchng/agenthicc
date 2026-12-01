---
title: "UXR-04: Say what Esc and Ctrl+C will do, and what state they left"
status: Implemented
version: 1.1.0
date: 2026-11-30
scope: "the interrupt keys during a turn and a workflow run: the hint row, what each key does to the draft being typed, the 'paused' label's lifecycle, how a paused or stopped run says it is resumable, and the progress counters beside it"
related_prds: [UXR-01, UXR-02, UXR-03, PRD-274, PRD-275, PRD-279, TUX-04, TUX-10, AGX-13]
tags: [tui, interrupt, goal-flow, workflow, status-line]
---

# UXR-04: Say what Esc and Ctrl+C will do, and what state they left

Priority P0. Evidence: 6 VERIFIED, 1 LEAD. Uses UXR-02's transient channel for
two of its messages and UXR-03's partial answer for the interrupted turn.

## 1. Problem and evidence

All steps use a scratch `HOME`, a scripted provider and a 120x42 tmux pane;
`goal_flow` is started with `/workflow goal_flow` and a prompt, and the
scripted provider never calls the phase's transition tool, which is what a
weak or failing model does (the case the owner's long session hit).

### 1.1 One label per key, one effect for a plain turn (VERIFIED)

While a plain turn runs the hint row reads
`Esc pause · Ctrl+C cancel · ? shortcuts` (`tui/actions.py:140-158`: the
actions `composer.interrupt` "pause" and `composer.cancel` "cancel"). In a plain
turn there is nothing to pause. Press Esc at 13 s, or Ctrl+C at 3 s, and the
same row results:

```text
✾ Interrupted after 13s | 6:46 PM
  └ nothing was changed
```

Both keys dispatch `InterruptAgentCommand` and differ only in `disposition`
(`tui/input/capabilities.py:165-190`); for a plain turn the disposition changes
nothing the user can see. The hint promises a difference, and the user cannot
tell, before pressing, which key preserves anything.

### 1.2 Esc and Ctrl+C throw away the message being typed (VERIFIED)

Steps: start a 79 s turn; type `my next question` in the composer; press Esc.
The composer returns to its placeholder; the text is gone and is not in history.
`InterruptCapability.handle` calls `session._buf.clear()` before dispatching
(`capabilities.py:178`). The same happens on an idle composer: type
`draft text`, press Ctrl+C once, and the draft is cleared
(`unified_session.py:464-469`) beside a hint (`Press Ctrl+C again to exit.`,
UXR-02 §1.2) that does not say a draft was discarded.

### 1.3 "paused" has no way out on screen (VERIFIED)

Steps: `/workflow goal_flow`, send a prompt, wait for the second retry row
(`⟳ clarify: attempt 2 of 5; complete_clarification() was not called`), press
Esc at attempt 4. Result:

```text
✾ Interrupted after 3s | 6:48 PM
  └ nothing was changed
...
 ● Idle · ◆ goal_flow → Clarify 1/5 paused · opus-4.8 · workflow goal_flow · clarify
```

The scrollback says `Interrupted`; the status segment says `paused`; the glyph
says `Idle`; the hint row, which carries the keys, disappears when the turn is
idle. Nothing says that a message resumes the run or that `/workflow resume`
exists. (`components.py:318-340`, `_workflow_part`, draws the word.)

### 1.4 Resuming is silent and the counter jumps back (VERIFIED)

Sending a message while paused resumes the run with no `resumed` row. The
retry row that follows reads `attempt 2 of 5` although the run had reached
attempt 4 (`workflows/phase_lifecycle.py:148`). Whether the budget was
deliberately restored (PRD-275) or lost is not stated on screen.

### 1.5 A stopped run keeps "paused" and ends in "Done" (VERIFIED)

After attempt 5 an in-dialog question offers `Stop and save the run`. Choosing
it prints

```text
 ✗ goal_flow stopped in phase 'clarify': clarify phase never called complete_clarification() in 5 attempts ...
   Run 23123b2f is saved. /workflow resume 23123b2f63e547f3b2513ba4ad742478 to try again.
✾ Done in 43s across 5 turns | 6:49 PM
 ● Idle · ◆ goal_flow → Clarify 1/5 paused · opus-4.8 · workflow goal_flow · clarify
```

Three problems on one screen: a failed run ends in the success-flavoured
`Done in ...` row (`appender.py:1498-1530` suppresses it only for an
interrupted turn, `_activity_stopped`); the status still says `paused` for a run
that has stopped; and the run is named by 8 characters in one sentence and 32 in
the command beside it.

### 1.6 Two ratios that look alike (VERIFIED)

`Clarify 1/5` in the status line is phase 1 of 5 (`step = f"{index}/{total}"`,
`components.py:322`); `attempt 4 of 5` in the retry row is the fourth of five
attempts at that phase. Both are "N/5" and both are on screen at once.

### 1.7 Ctrl+C in a workflow run (LEAD)

The `cancel` disposition should end the run for good, while Esc pauses it
(`InterruptAgentCommand.disposition`). The screen does not say so. Confirm by
pressing Ctrl+C mid-phase and reading the status segment and the saved run
state (`/workflow` and `agenthicc runs list`).

## 2. Goals

1. The hint row names the effect of each key in the current context.
2. Interrupting never destroys a draft.
3. A paused or stopped run says, on screen, what state it is in and how to leave
   it.
4. Progress numbers say what they count.

## 3. Non-goals

- Changing what Esc and Ctrl+C do to a run (PRD-275, PRD-279 own that).
- A new key for resume. A message and `/workflow resume` already work.

## 4. Product contract

| Context | Hint row | Esc | Ctrl+C |
|---|---|---|---|
| Plain turn | `Esc stop · ? shortcuts` | stop the turn | same; not listed |
| Workflow run | `Esc pause run · Ctrl+C cancel run` | pause; resumable | cancel; not resumable |
| Subagents running | `Esc stop turn (agents keep running)` | stop the parent turn | cancel agents |

(The third row is verified against `composer.interrupt` semantics before the
wording is final; see FR-2.)

On pause, one persistent row:

```text
 ⏸ goal_flow paused at Clarify (attempt 4 of 5). Send a message to continue, or /workflow resume.
```

On resume: `▶ goal_flow resumed at Clarify (attempt 5 of 5)`, or
`attempt budget restored (1 of 5)` if PRD-275 intends a reset. On a stop that
saves the run: the failure row, then `Stopped after 43s across 5 turns` in
place of `Done`, then the status segment `Clarify · stopped` and the idle row
shows `/workflow resume` once in the transient line. The status segment draws
`phase 1 of 5` and, during retries, `attempt 4 of 5`. A run is named by one
id, the same text the command accepts.

## 5. Functional requirements

- FR-1. The interrupt hint is computed from the live context (turn kind,
  workflow handle, running subagents) by a function next to `Action` in
  `tui/actions.py`, not a static string; the keymap's rebinding still works.
- FR-2. Audit `InterruptAgentCommand` consumers (`runners/tui_session.py`) and
  record what `pause` and `cancel` do for each context; the table in section 4
  is generated from that, not typed.
- FR-3. `InterruptCapability` and `_ctrl_c_sequence` stop clearing the buffer
  while a turn runs. On an idle composer the first Ctrl+C clears the draft only
  after pushing it onto the input history and the undo stack; the arming notice
  (UXR-02 FR-3) says `Draft cleared; up arrow restores it. Ctrl+C again to exit.`
- FR-4. A pause and a resume each print one persistent row (section 4), from the
  workflow handle's lifecycle transition, once per transition.
- FR-5. The `paused` label is shown only while `lifecycle in {"paused","pausing"}`;
  a stopped run shows `stopped`, a completed one nothing.
- FR-6. `_render_activity_complete` prints `Stopped after ...` when the activity
  ended in a workflow stop or failure, and never `Done`.
- FR-7. One id format: the saved-run sentence and the command use the same
  text, and `/workflow resume` accepts any unique prefix of at least 6
  characters (the child-workflow path already matches with `startswith`; confirm
  whether the top-level path does, and make both the same).
- FR-8. `_workflow_part` writes `phase N of M`; `phase_lifecycle.py` writes
  `attempt N of M` and says `attempt budget restored` when it resets.

## 6. Non-functional requirements

- **First-prompt module budget.** No new import on the first-prompt path; the
  hint function is in `tui/actions.py`, already imported.
- **Accessibility.** Pause, resume and stop rows are `Notice`-style with words
  (`Paused:`) under `screen_reader`; the hint row text is the same sentence the
  announcer reads.
- **Replay.** The new rows derive from existing workflow lifecycle events and
  replay identically (no new event kind unless FR-4 finds none carries the
  attempt number; then one `workflow_lifecycle` field is added and documented
  in `kernel/events.py`).
- **Types.** No `Any`.

## 7. Acceptance criteria

1. With a plain turn running the hint row has no `Ctrl+C cancel`; during a
   workflow run it has both effects named.
2. Type `abc` during a turn, press Esc: the composer still holds `abc`.
3. Idle composer, `abc`, Ctrl+C: composer empty, up arrow returns `abc`.
4. The paused goal_flow screen contains the pause row and `paused`; after a
   message the screen contains the resume row; after Stop it contains
   `Stopped after`, no `Done in`, and no `paused`.
5. The attempt number after a resume is the number the resume row states.
6. `/workflow resume 23123b` resumes the run whose id starts so.

## 8. Test plan

- Unit: hint function table test (`tests/unit/test_interrupt_hint.py`);
  capability tests extended in `tests/unit/test_composer_tux04.py`;
  `_workflow_part` rendering; `_render_activity_complete` for a stop.
- Integration: `tests/integration` goal_flow scenario with a transport that
  never calls the transition tool (reuse `tests/goal_flow_campaign`), pausing at
  attempt 4 and resuming by message.
- E2E: pyte harness (`tests/e2e/test_transcript_view_e2e.py` style) for
  criteria 2-4. Manual: the tmux steps in section 1.
- `workflow_recovery` nox session must still pass.

## 9. Rollout and compatibility

One release. The hint text changes; user key bindings are untouched. No change
to persisted state unless FR-4's field is needed, in which case readers ignore
it. Update `docs/guides/tui.md` (Key bindings, status line) and
`docs/guides/goal-runs.md` / `workflows.md`.

## 10. Files to change

`src/agenthicc/tui/actions.py`, `tui/input/capabilities.py`,
`tui/input/unified_session.py`, `tui/workspace/components.py`,
`tui/workspace/appender.py`, `runners/tui_session.py`,
`workflows/phase_lifecycle.py`, `tui/suggestions.py`
(`composer.interrupt` tip wording), `docs/guides/tui.md`.

## 11. Risks

- Keeping the draft during an interrupt can send it by accident on the next
  Enter; the draft stays unsent until the user submits, as for any typed text.
- Hint rows change length; at 60 columns the row must still fit (UXR-05 covers
  the narrow cases).

## 12. Traceability

TUX-04 (composer undo and history), TUX-10 (interrupted rows), PRD-274 (say why a
workflow stopped), PRD-275 (attempt policy), PRD-279 (resumability). TUX-10
printed the `Interrupted` row; no PRD covers the hint, the draft, the paused
label or the stop wording.

## 13. Implementation record

Implemented 2026-12-01. Where the code audit (FR-2) contradicted the text above,
the audit was followed; the deviations are listed first.

### Deviations from the text above

1. **Ctrl+C in a workflow run is not "not resumable" (section 1.7, the section 4
   table).** Pressing Ctrl+C mid-phase cancels the turn through
   `TUISession._fail_workflow_run("cancelled", kind="user_cancelled")`, which
   finalizes the run as `paused` with a saved checkpoint and
   `pause_reason="user_cancelled"`. The run is attached, a message or
   `/workflow resume` continues it, and only `/workflow reset` discards it. The hint
   therefore reads `Ctrl+C stop run`, not `cancel run`; the status segment says
   `stopped`; one row says `goal_flow stopped at Clarify (attempt 3 of 5). Send a
   message to continue, or /workflow resume <id>.`
2. **Third row of the table (subagents).** A foreground subagent pool is aborted
   with the turn (`parent_cancelled`; `tests/integration/test_direct_session_handoff.py`
   shows the one exception, a pool that Ctrl+B moved to the background first).
   Only background subagents keep running. The hint is `Esc stop turn and agents`
   for foreground agents and `Esc stop turn (agents keep running)` for background
   agents; Ctrl+C is listed in neither, since it does what Esc does.
3. **Attempt budget.** PRD-275 does not persist the count, so a resume always
   starts the phase's attempts again: the resume row says `attempt budget
   restored (1 of 5)` when attempts had been spent, and the next retry row reads
   `attempt 2 of 5`.
4. **No new event field.** The attempt number is carried by the row's own
   payload (`attempt`, `attempt_limit` on the `system` event) and by presentation
   state on the run handle that is never checkpointed; no kernel event changed.
5. **Run id.** The saved-run sentence and the command both name the run by its
   first eight characters (`run_id_ref`); `/workflow resume` accepts any unique
   prefix of at least six characters, for the top-level and the child path
   (`match_run_id`).

### Automated evidence

| Criterion | Test coverage |
|---|---|
| 1. No `Ctrl+C cancel` on a plain turn; both effects in a workflow run | [Unit](../../tests/unit/test_interrupt_hint.py): the table of contexts, the rendered hint row, a rebound key, the screen-reader sentence, 60 columns; [e2e](../../tests/e2e/test_interrupt_keys_e2e.py) on a pyte screen |
| 2. `abc` typed during a turn survives Esc | [Unit](../../tests/unit/test_composer_tux04.py) (`test_esc_during_a_turn_keeps_the_draft`, Ctrl+C too); [integration](../../tests/integration/test_interrupt_keys_uxr04.py) through a real session; e2e on the pyte screen |
| 3. Idle `abc` + Ctrl+C clears; up arrow returns it | Unit (`test_ctrl_c_on_an_idle_composer_clears_the_draft_but_up_arrow_restores_it`, undo, second Ctrl+C exits); e2e |
| 4. Pause row and `paused`; resume row; `Stopped after`, no `Done in`, no `paused` | Integration `test_pause_at_attempt_four_resume_by_message_then_stop` (a transport that never calls the tool); [unit](../../tests/unit/test_workflow_status_uxr04.py) for the status segment and the closing row; e2e on the pyte screen |
| 5. The attempt number after a resume is the one the row states | The same integration test: handle attempt `(1, 5)` after the resume, first retry row `attempt 2 of 5` |
| 6. `/workflow resume 23123b` resumes the run | Integration `test_workflow_resume_takes_a_unique_prefix_of_six_characters`, `test_an_ambiguous_prefix_is_refused_with_its_candidates`; unit `match_run_id` cases |
| FR-8 and section 1.7 | Unit status-segment tests (`phase N of M`, `attempt N of M`); integration `test_ctrl_c_stops_the_run_and_saves_it_so_a_message_continues_it` |
