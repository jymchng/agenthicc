---
title: "PRD-274: Say Why a Workflow Stopped When a Phase Runs Out of Attempts"
status: Implemented (core)
version: 1.0.0
created: 2026-11-29
scope: "what the transcript, the scroll buffer, the agents hub detail page and the pause notice show when a workflow runner returns a failed state without raising, as goal_flow does when a phase's attempts are exhausted"
related_prds:
  - PRD-173 # Recoverable workflow errors and failure checkpoints
  - PRD-194 # goal_flow runtime phase control
  - PRD-275 # goal_flow attempt policy
tags:
  - goal_flow
  - workflows
  - tui
  - observability
---

# PRD-274 — Say why a workflow stopped

## 1. The report

> Sometimes the agent executing `goal_flow` stops halfway. I suspect attempts
> running out, but it is not obvious from the transcripts, in the TUI scroll
> buffer or the agents hub detail page.

**The suspicion is correct, and the cause is recorded, but it is never shown.**
Worse, the one message that does appear blames the provider.

## 2. What happens (reproduced)

A real `TUISession` running `goal_flow`, with a scripted model that answers in
prose and never calls the phase's transition tool.

| Observed | Value |
|---|---|
| Model requests | 5, then the run stops |
| Conversation events written | 1 `user_message`, 5 `turn_start`, 5 `text`, 5 `turn_complete`, 1 `activity_complete` |
| `error`, `system` or any failure event | none |
| The last thing in the transcript | The model's own text ("I have finished everything, all done.") and a normal turn-complete line |
| Workflow handle | `paused`, `failure_kind` = `phase_execution` |
| The reason, in `handle.context.fail_reason` | `clarify phase never called complete_clarification()` |
| The only notice shown | A transient line: "⚠ Workflow 'goal_flow' paused in phase 'clarify' after non-retryable provider error. Saved run …; fix the provider/model configuration if needed, then use /workflow resume …" |

So from the user's side: the agent says it is done, and the session goes idle.

### 2.1 The same thing in real sessions

From the owner's saved sessions (read only, 2026-11-29):

| Observed | Value |
|---|---|
| Checkpoints recording a "never called" or "never reported" reason | 42 in `goal_flow`, and 22 more across `reconstruct_site`, `repo_builder`, `site_imitate`, `make_book`, `make_pdf_book`, `make_youtube_short` and `make_pdf_novel` |
| Reminder turns sent to the model, in the five sessions that can be counted | 1,673 |
| Of those, shown in the transcript as a message | 0 |
| Conversation events of kind `error` or `system` that mention the reason, in the 14 `goal_flow` sessions | 0 |
| How a paused run's stored transcript ends (one run inspected) | The agent's text, "Everything is confirmed green and the goal-5 (F7) work stands complete…", then `turn_complete` |

That session had 187 turns and 30 user-message events. So the silent stop, the
hidden reminders and the generic reach of the problem are all visible in real
use, not only in the reproduction.

## 3. Why

### 3.1 Five attempts, then a silent return

Every phase of `goal_flow` is a loop of `_MAX_ATTEMPTS = 5` invocations
(`workflows/goal_flow/runner.py`). An invocation that ends without the
transition tool being called is retried with a reminder such as "Call
complete_clarification(notes) now." After the fifth, the phase sets
`ctx.fail_reason` and returns `GoalState.FAILED`. The run loop exits and the
runner returns normally. Eight distinct reasons can be set this way, one per
phase plus three consistency checks.

The runner writes nothing to the conversation when this happens.
`fail_reason` goes only into the checkpoint.

### 3.2 The session handles "returned failed" differently from "raised"

`runners/tui_session.py` has two paths:

| Path | When | What the user gets |
|---|---|---|
| `_fail_workflow_run` | The runner raised | A durable `error` conversation event with the message, plus a notice |
| The returned-failed branch | The runner returned with a `FAILED` state | `handle.finalize_failure(fail_reason, kind="phase_execution")`, a **transient** notice, and a `workflow_paused_after_error` session event. No conversation event |

A transient notice is dismissed after two seconds and is not part of the
transcript, so it is in neither the scroll buffer nor a replay. The agents hub
detail page renders conversation events, so it has nothing to show either.

### 3.3 The notice is wrong

`_workflow_pause_notice` chooses its wording from the handle's
`failure_retryable`. For a failure with no provider exception that field ends up
false, and the notice says "after non-retryable provider error … fix the
provider/model configuration". There was no provider error. The real reason is
on the handle and is not used.

### 3.4 The retries themselves are invisible

The reminder sent on attempts two to five is a prompt to the model, not a
conversation event: the reproduction shows one `user_message` for five turns.
Nothing shows "attempt 3 of 5". A user watching sees the agent repeat itself
with no sign that a budget is being spent.

## 4. This is not only goal_flow

The returned-failed branch is generic. `code_plan`, `create_workflow` and any
generated workflow built on the documented runner pattern (state enum, a
`FAILED` state, `fail_reason` on the context) reach the same silent path.
`create_workflow` teaches that pattern, so every authored workflow inherits it.

The headless and background paths do better: `runners/headless.py` copies
`fail_reason` into the run's error. The gap is in the interactive session.

## 5. Proposal

### 5.1 A durable event when a workflow stops

When a runner returns failed, the session appends one conversation event,
exactly as the raised path does, carrying:

- the workflow and the phase;
- the reason (`fail_reason`), bounded and redacted as other error text is;
- the attempt count when the runner supplies one;
- the run id and the resume command.

Rendered in the scroll buffer as an error row, for example:

```
✗ goal_flow stopped in phase 'implement': the agent did not call
  goal_implemented() in 5 attempts. Run 5943da87 is saved.
  /workflow resume 5943da87 to try again.
```

Because it is a conversation event it appears in the scroll buffer, in a replay,
in the session export and in the agents hub detail page with no further work
there. The hub's row for the session shows the same one-line reason.

### 5.2 A truthful notice

`_workflow_pause_notice` states the recorded reason. It mentions the provider
only when the failure came from a provider exception.

### 5.3 Visible attempts

Each retry of a phase publishes a small activity line ("implement: attempt 3 of
5; the transition tool was not called"). The phase lifecycle helpers
(`workflows/phase_lifecycle.py`) already publish phase annotations; the attempt
number is one more field. This makes exhaustion predictable instead of sudden.

### 5.4 One helper, so generated workflows get it too

Runners report exhaustion through one shared function instead of setting
`fail_reason` by hand: it records the reason, the phase, the attempts used and
the tool that was expected. `goal_flow`, `code_plan` and `create_workflow` use
it; the `create_workflow` template and runner guide use it, so authored
workflows do as well. The session reads that structured record, falling back to
`fail_reason` for workflows that predate it.

## 6. Acceptance criteria

1. In the reproduction of section 2, the transcript ends with an error event
   naming the phase, the missing tool call and the attempt count.
2. That event is in the scroll buffer, in `/replay` of the session, and in the
   agents hub detail page.
3. The pause notice contains the recorded reason and no mention of a provider
   when no provider exception occurred.
4. Attempts two to five are each visible as an activity line.
5. A workflow that raises still behaves as today.
6. A workflow with only a legacy `fail_reason` gets the event with that text.
7. Headless and background runs report the same reason they do today.
8. A run that stopped this way resumes with `/workflow resume` as today.

## 7. Risks

| Risk | Mitigation |
|---|---|
| Two messages for one failure (event and notice) | The notice becomes a one-line pointer to the event |
| `fail_reason` text written by a generated workflow contains sensitive data | The same bounding and redaction the raised path applies |
| Attempt lines add noise | One compact line per retry, none on the first attempt |

## 8. Not verified

- Only the clarify phase was reproduced. The other phases use the same loop and
  the same return path, read in code, not run.
- Whether an invocation that ends by reaching its own turn limit (10, 6, 25, 12
  and 4 turns for the five phases) shows anything. That is a second way a phase
  can end without its tool being called, and was not investigated.
- The agents hub detail page was read, not driven: the claim that it shows
  nothing rests on it rendering conversation events and none being written.
- Why `failure_retryable` is false for this failure was not traced beyond the
  observed notice text.

## 9. Implementation record

Shipped as 1.0.0.

| Piece | Where |
|---|---|
| A durable `error` event when a runner returns failed, with a stable event id | `TUISession._finalize_returned_workflow`, `_workflow_stop_message` in `runners/tui_session.py` |
| The pause notice mentions a provider only when the handle recorded a provider, a model or a status code | `TUISession._workflow_pause_notice` |
| `announce_phase_retry`, `phase_exhausted_reason` | `workflows/phase_lifecycle.py` |
| `goal_flow` calls both at its five phase loops; nothing else in it changed | `workflows/goal_flow/runner.py` |

Tests: `tests/integration/test_workflow_stop_visibility.py` reproduces section 2
on a real session and asserts criteria 1, 3 and 4, and that a provider failure
is still described as one.

Differences from the proposal:

- **No separate structured record (section 5.4).** The reason is one standard
  sentence in `fail_reason`, which the session shows as written. A second
  record would have duplicated it. A workflow with any other `fail_reason` text
  gets the same error row (criterion 6).
- **`goal_flow`'s reason text gained "in 5 attempts".** Saved checkpoints with
  the old wording still load and display.

Not shipped:

| Item | State |
|---|---|
| Visible retries in `code_plan`, `create_workflow` and the other runners (5.3, 5.4) | Not done. Each has its own loop; they still get the durable stop message, which is generic |
| The `create_workflow` template and runner guide using the helpers (5.4) | Not done; belongs with PRD-271 and PRD-273, which rewrite that guidance |
| Agents hub row showing the reason (5.1) | The detail page shows the event because it renders conversation events; the one-line row summary was not changed |
| Criterion 2 (replay and hub detail) | Follows from the event being a conversation event; not separately tested |
