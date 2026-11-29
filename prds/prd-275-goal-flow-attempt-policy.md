---
title: "PRD-275: What goal_flow Should Do When a Phase Keeps Ending Without Its Transition"
status: Implemented
version: 1.0.0
created: 2026-11-29
scope: "the attempt budget of goal_flow's phases: its size, whether it is configurable, what a retry tells the model, and what happens at exhaustion"
related_prds:
  - PRD-194 # goal_flow runtime phase control
  - PRD-274 # Say why a workflow stopped
tags:
  - goal_flow
  - workflows
---

# PRD-275 — goal_flow attempt policy

PRD-274 makes the stop visible. This PRD asks whether the stop should happen
the way it does. It is separate because PRD-274 is a defect fix and this is a
behaviour choice.

## 1. Today

All in `workflows/goal_flow/runner.py`:

| Fact | Value |
|---|---|
| Attempts per phase invocation | `_MAX_ATTEMPTS = 5`, a module constant, not configurable |
| Turns per attempt | clarify 10, decide_goals 6, implement 25, verify 12, summarize 4 |
| Retry message | One line: "Call `<tool>` now." |
| At exhaustion | The whole run goes to `FAILED` and pauses |
| After `/workflow resume` | The phase is re-entered; its loop starts again (read in code, not run) |

Two things follow.

- **A long implementation can exhaust the budget while working.** An attempt
  ends when the turn stops without the tool call, for any reason: the model
  wrote a summary instead of calling the tool, or it reached the attempt's turn
  limit mid-task. Five such endings stop the run even if each made progress.
- **The retry message assumes the work is finished.** "Call goal_implemented()
  now" is right when the agent forgot the tool, and wrong when it was
  interrupted halfway: it tells an agent with unfinished work to declare
  completion.

## 1a. Evidence from real sessions

Measured on 2026-11-29 from the owner's saved sessions (`/root/.agenthicc/sessions`,
read only). 42 `goal_flow` runs in 14 sessions recorded a "phase never called
its tool" reason: 30 in implement, 8 in verify, 2 each in clarify and
decide_goals. Five of those sessions have journals new enough to tell a workflow
turn from a reminder turn; the figures below are from those five.

| Measure | Value |
|---|---|
| `goal_flow` turns | 3,448 |
| Turns that were reminder turns ("Call `<tool>` now.") | 1,673, which is 49% |
| Reminder turns in which the agent went on calling tools | 1,667 of 1,673 |
| Runs of consecutive reminders: one, two, three, four | 742, 209, 87, 63 |
| Runs of four (the budget used up) | 63 |
| Of those, runs in which the agent was calling tools throughout | 63 of 63 |
| Tool calls made inside those 63 exhausted runs | 6,033: about 24 per turn |

What this shows:

- **Half of all `goal_flow` turns begin with a reminder.** Ending a turn without
  the transition tool is the normal case, not a rare lapse.
- **The agent was working every time the budget ran out.** In none of the 63
  exhaustions was it idle or only talking.
- **About 24 tool calls per turn is the turn limit.** The implement phase allows
  25 turns per attempt. This fits "the attempt ended because it hit its turn
  limit mid-task", which is the case section 1 called possible. It is an
  inference from the average, not a per-turn check.
- So the reminder "Call goal_implemented(summary, files) now." is being sent,
  again and again, to an agent that is in the middle of the work.

This replaces the first item under "Not verified" below.

## 2. Proposal

### 2.1 Distinguish "forgot the tool" from "still working"

At the end of an attempt the runner already knows whether the turn used tools
and changed files (the turn-complete event carries `tools` and `wrote`).

| The attempt ended with | Retry message | Counts against the budget |
|---|---|---|
| No tool calls and no changes (the agent only talked) | "You have not called `<tool>`. If the work is done, call it now; if not, continue." | Yes |
| Tool calls or changes (it was working and stopped) | "Continue the work. Call `<tool>` when the goal is implemented." | No, up to a separate progress ceiling |

This keeps the guard against an agent that will never call the tool, and stops
penalising one that is making progress.

### 2.2 Make the budget a parameter

`max_phase_attempts` in `GoalFlowParams`, default 5, with the same bounded
parsing as `max_goals`. A hard ceiling stays so a run cannot loop forever.

### 2.3 Ask the user before giving up, when someone is there

In an interactive session, exhaustion asks one question through the existing
`ask_user` tool: continue this goal, skip it, or stop. `goal_flow` already has
skip and postpone for a goal (PRD-194), so "skip" is an existing operation. A
timed-out or unattended question falls back to today's behaviour: pause.

In headless and background runs nothing changes: pause with the reason.

### 2.4 Say what was achieved

The stop message of PRD-274 includes the goal list with each goal's status, so
"stopped halfway" shows how far it got: which goals are satisfied, which was
active, which are pending.

## 3. Acceptance criteria

1. An attempt that used tools or changed files and ended without the transition
   is continued with the "continue" message and does not consume an attempt.
2. Five consecutive attempts with no tool call and no change still stop the run.
3. `max_phase_attempts` in `[workflows.goal_flow]` changes the budget; an
   invalid value falls back to the default.
4. In an interactive session, exhaustion asks once; each answer does what it
   says; a timeout pauses.
5. A run cannot exceed the hard ceiling whatever the settings.
6. Checkpoints written before this change still resume
   (`nox -s workflow_recovery`).

## 4. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Should progress-making attempts be free? | Yes with a ceiling; or count everything as today | Yes, with a ceiling |
| Ask before giving up? | Ask when interactive; or always pause | Ask when interactive |
| Default budget | 5; or higher | Keep 5 once progress no longer counts |
| Apply the same policy to `code_plan` and generated workflows? | Now; or `goal_flow` first | `goal_flow` first, then move it into the shared helper of PRD-274 |

## 5. Risks

| Risk | Mitigation |
|---|---|
| "Progress" is gamed by a model that keeps making trivial tool calls | The separate progress ceiling, and the hard ceiling |
| The question interrupts an unattended interactive session | The existing question timeout; on timeout, pause |
| Behaviour change for saved runs | The budget counter is not persisted today, so there is nothing to migrate |

## 6. Not verified

- That each of those turns ended at its turn limit. The average of about 24
  tool calls per turn fits a 25-turn limit; individual turns were not checked.
- Nine of the 14 sessions have older journals without the field needed for this
  count and are not in the table.
- The resume behaviour in section 1.
- No prototype was built.

## 7. Implementation record

Shipped as 1.0.0, on top of PRD-274. The owner accepted the recommendations of
section 4 (2026-11-29).

| Piece | Where |
|---|---|
| `PhaseAttempts`: two budgets, the reminder, the reason, the transcript lines | `workflows/phase_attempts.py` (new) |
| `ask_before_giving_up` | `workflows/phase_attempts.py` |
| `max_phase_attempts` (default 5, bounded to 20) | `GoalFlowParams`, `GoalFlowWorkflow.build_params` |
| The five phase loops use `PhaseAttempts`; `_give_up` asks, continues, skips or fails | `workflows/goal_flow/runner.py` |
| `GoalContext.goal_progress_text()` in the question and the stop reason | `workflows/goal_flow/runner.py` |

`goal_flow` was not rewritten: its states, prompts, tools, checkpoints and
per-phase turn limits are unchanged. The edit replaces the `for attempt in
range(...)` line of each loop, the fixed reminder string, and the two lines
that set the failure.

How "worked" is decided: the runtime wrote a `tool_complete` or `file_modified`
conversation event during the attempt. A failed tool call counts; the working
budget bounds an agent that makes pointless calls.

Tests: `tests/unit/test_phase_attempts.py` (24) and
`tests/integration/test_goal_flow_attempt_policy.py` (8, three of them on a
real session with a scripted model) cover criteria 1 to 5.

Differences from the proposal:

- **The working budget is three times the idle budget** (15 by default, 60 at
  most). The PRD said "a separate progress ceiling" without a number.
- **Idle attempts are counted in total, not consecutively.** A run of
  talk, work, talk, work… stops after five talking attempts.
- **"Keep trying" is honoured at most three times** for one goal and phase;
  after that the run stops without asking. This is the hard ceiling of
  criterion 5: at most 4 × (5 + 15) attempts by default.
- **The stop reason carries goal counts by status**, not the full goal list;
  the list is in the checkpoint and on screen.

Not shipped or not verified:

| Item | State |
|---|---|
| Criterion 6 (older checkpoints resume) | No checkpoint field changed; the existing `goal_flow` resume tests pass. `nox -s workflow_recovery` was not run locally; CI runs it |
| The 25-turn limit of the implement phase | Unchanged. The owner was asked and has not decided; with this change reaching it no longer costs an attempt |
| The same policy in `code_plan` and generated workflows | Not done, as recommended; the helper is ready for them |
| A timed-out question | Covered by a unit test of `ask_before_giving_up`, not on a real session (the wait is five minutes) |
