---
title: "COMM-06: A background session stays alive, idle, for its terminals and wakes the agent when one ends"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P0
related_prds:
  - COMM-00
  - COMM-01
  - COMM-02
  - COMM-05
  - prd-270
  - prd-149
  - SUBAGENT-19
---

# COMM-06 — A background session stays alive, idle, for its terminals and wakes the agent when one ends

> **Extended by [SUBAGENT-35](../subagents-nov/SUBAGENT-35-wake-background-runners-for-pools.md).**
> The same hold now also covers subagent pools the agent started in the background
> (issue #68), with one set of bounds. As part of it `background/terminal_hold.py` became
> `background/idle_hold.py`, the settings `terminal_hold_enabled`, `terminal_hold_max_s` and
> `terminal_hold_max_wakes` became `idle_hold_enabled`, `idle_hold_max_s` and
> `idle_hold_max_wakes` (the old names are refused), `bind_terminal_hold` and
> `turn_holds_for_terminals` became `bind_idle_hold` and `turn_holds_open`, and the exit
> reason `terminal_hold_expired` became `idle_hold_expired`. This document keeps the
> names it shipped with; the "worker does not start background pools" remark under Risks
> no longer holds.

Owner requirement, verbatim: "A backgrounded terminal when done must notify an IDLE
backgrounded foreground agent."

An agent can be sent to the background (`--detach`, `/background`, `agents resume`
and `agents retry`, a schedule, `/loop`) and then runs as a detached worker process.
That agent can start a command with `background: true`, or take one over with
Ctrl+B before it was detached. When the agent's turn ends the agent is **idle**.
When the command later ends, the agent must hear about it and act on it, without the
operator typing "is it done?".

## Problem

COMM-02 and PRD-270 gave the interactive session this behaviour: a finished
terminal becomes a durable `terminal` notice, is delivered at a tool boundary, and
wakes an idle session. A detached worker does not get it, and it is worse than not
being told: **the command is killed.**

## Evidence

Each row was read in the source at `origin/main` (`6b184ef3`); the last row was also
run.

| # | Fact | Where |
|---|---|---|
| E1 | A worker runs `_execute()`, which ends in `_run_direct_turn`, and returns `SessionStatus.COMPLETED` with the exit reason `turn_complete` (or `idle_after_thinking` for a detached goal). | `background/worker.py`, `run_worker` and `_execute` |
| E2 | The `finally` block of `run_worker` then calls `_close_headless_session`, which awaits `terminal_manager.close()`, and `close()` stops every live terminal (`reason="session closed"`). | `runners/headless.py`, `_close_headless_session`; `background/terminals.py`, `TerminalManager.close` |
| E3 | So the command a worker's agent backgrounded is killed the moment the agent goes idle, and no process is left to notify anyone. | E1, E2 |
| E4 | A worker turn binds no notice source (`current_notice_source()` is `None` in it), so `turn_announces_terminals(manager)` is false and the receipt says "No completion notice is delivered in this context. Call wait_terminal …". | `runners/agent_turn_context.py`; PRD-270 section 4.1 |
| E5 | `deliver_session_background_notices(session)` already delivers terminal notices at the start of a worker turn (`_run_direct_turn`), so delivery at a turn boundary exists. Nothing starts a turn for an idle worker. | `subagents/delivery.py`; `background/worker.py` |
| E6 | PRD-270 N3 and section 7 name the missing piece: "Promising otherwise would need the runner to hold the process open for unfinished terminals, which is a separate decision (how long, and what of a command that never ends)." | `prds/prd-270-…md` |
| E7 | The interactive wake is `_schedule_subagent_wake`: notices are claimed, a turn key `subagent-wake:<sha256 of the sorted message ids>` is derived, `agent_task_body("", wake_ids=…)` delivers the notices into the journal and memory, and `_run_agent_turn("", subagent_wake_key=…)` runs on them. | `runners/tui_session.py` |
| E8 | A worker's session record is `RUNNING` with a heartbeat every second (`store.heartbeat(activity=…)`); the owner lease is bound to the process, not refreshed; cancellation is `CANCELLING` plus SIGTERM to the worker's process group, then `stop_persisted_session_terminals`. | `background/worker.py`, `background/supervisor.py`, `runners/session_lease.py` |
| E9 | Measured: with the hold turned off, the real-worker integration test of this PRD ends with the agent's terminal in state `stopped` and two provider requests, never a third. | `test_a_worker_with_the_hold_turned_off_finishes_and_tells_the_agent_to_wait` |

## Goals

1. A terminal that a worker's agent started, or took over, that is still running when
   the agent ends its turn is **not stopped**: the worker stays alive, idle.
2. When such a terminal reaches a final state, the agent is woken in the same
   session with the same runtime notice an interactive session gets (outcome, return
   code, duration, untrusted output tail), through the same source, message id and
   wake mechanism. It acts on it. The worker then goes idle again, or finishes when
   nothing is left to wait for.
3. Every hold is bounded, and an operator can end it.
4. The agents list, hub and `agents status` show the held state truthfully.
5. The receipt promises the notice only where it will arrive, and says what is true
   about a service.

## Non-goals

- `--headless` runs. They have no session record, no heartbeat and no operator who
  can see or cancel a hold. PRD-270 N3 stands for them.
- Reattaching to a terminal after a worker's process died. A terminal left behind is
  `orphaned` and announced once, as COMM-02 and PRD-279 define.
- A new session status, a new store field or a new event.
- Changing the notice text, its untrusted framing, redaction, the cap of eight per
  boundary or the idempotent message id `terminal:<id>:<final state>`.

## Design

### Decisions

1. **What holds the worker.** A terminal of the worker's own session that is
   `active` (`starting`, `running`, `stopping`) and whose `lifecycle` is not
   `service` (`held_terminals`). That is every terminal the agent's tool calls
   created or took over, because a manager lists only its own session's records. A
   terminal the agent already read (`wait_terminal`, `inspect_terminal`,
   `stop_terminal`) is not active or is already observed, so it holds nothing and
   produces no notice.
2. **A service never holds.** It runs while the session runs and is stopped with it,
   as before. Its unexpected exit is announced when the worker is alive anyway
   (held for a one-shot terminal), by the ordinary notice path. Its receipt in a
   holding session says so: "runs as a service only while this background session
   does … it stops it when you end your turn" (`completion_guidance(..., worker=True)`).
3. **Where it lives.** `background/terminal_hold.py` holds the decisions and the loop
   (`held_terminals`, `hold_open`, `stop_held`, `deliver_hold_expiry`,
   `worker_notice_source`, `hold_activity`); `run_worker` supplies the callbacks that
   touch the session record and run a turn, and runs the hold after `_execute()` and
   before finalization, inside the bindings the turns need.
4. **The wait is the manager's change signal.** `hold_open` subscribes once to
   `TerminalManager.changed` and waits on an event it sets; nothing polls a terminal.
   The loop also looks at the session record and the clock every `HOLD_POLL_S`
   (1 s). That timer exists for the stop check and the limits, and a test
   (`test_the_hold_waits_for_the_terminal_and_wakes_once_when_it_ends`) sets it to 600 s
   to prove a terminal is noticed without it.
5. **The wake is the interactive one, not a second one.**
   - The worker binds a `JournalNoticeSource` built exactly as `TUISession` builds it
     (`worker_notice_source`: the journal, the session's pool registry, the terminal
     manager). A terminal notice therefore has the same message id, the same
     boundaries (tool boundary of a turn, idle wake) and the same idempotency.
   - The wake turn is `_run_direct_turn(session, request, wake_key=key)`:
     `deliver_session_background_notices` writes the pending notices into the journal
     and memory, and `_run_agent_turn("", subagent_wake_key=key)` runs the provider
     on them. `key` is `wake_turn_key(message ids)`, the function the TUI and the
     workflow phase host now share (it replaces their inline `sha256`). If nothing
     could be delivered (the conversation's tool history needs recovery) the wake
     declines and the hold ends, instead of spinning.
   - One wake delivers every notice pending (at most eight terminal notices per
     delivery, as COMM-02), so a burst is one turn.
6. **Bounds.** All are mandatory and validated in `background/settings.py`:

   | Bound | Setting | Default | Range |
   |---|---|---|---|
   | Idle wait for the next terminal to end | `[background] terminal_hold_max_s` | `3600` s | 1 to 604800 (zero is refused: there is no unbounded hold; `terminal_hold_enabled = false` turns the hold off) |
   | Wake turns for finished terminals | `[background] terminal_hold_max_wakes` | `50` | 1 to 10000 |
   | The worker's wall timeout | `[background] wall_timeout_s`, when set | `0` (none) | the hold never outlasts it, and a wake turn runs under what is left of it |
   | Switch | `[background] terminal_hold_enabled` | `true` | |

   The idle limit applies to each idle period: a wake, or a message the operator
   sent, starts a new one. The wake limit and the wall timeout bound the whole run,
   so a model that keeps starting instant commands is stopped by the wake limit. The
   default is one hour because a build or a test run that is expected to finish
   normally does, and a command that was meant to be a service but was started as a
   one-shot is not held for a day.
7. **What the end of a hold does.** `hold_open` returns `released` (nothing left),
   `expired` (a limit ran out, or a wake could not deliver) or `lost` (the session was
   cancelled, deleted or taken over).
   - `released`: the outcome is recomputed after the wakes (`_direct_turn_outcome`,
     so `idle_after_thinking` still applies to a detached goal) and the worker
     finalizes normally.
   - `expired`: `stop_held` stops every held terminal (gracefully, then forced, as
     `stop_terminal`), `deliver_hold_expiry` writes the notice
     `terminal:<id>:stopped` into the conversation with the reason and the output
     tail (and any terminal that ended without a wake, when the wake limit ran out, is
     delivered the ordinary way), so a resumed agent reads what became of its command, and the session
     finishes `completed` with `worker_exit_reason = terminal_hold_expired` and an
     activity such as "Turn complete; stopped term-ab12 because it had waited 3600
     seconds for a terminal to end (background.terminal_hold_max_s)". It is
     `completed`, not `failed`, because the agent's turn did complete; the exit
     reason and the activity are what say it did not get the command's result.
   - `lost`: the outcome is `cancelled` (exit code 130) and the worker finalizes at
     once; `_finalize_worker` already completes `CANCELLING` as `CANCELLED`, and the finalizer stops the terminals as it
     always did (`terminal_manager.close()`). With the supervisor's SIGTERM the
     process ends without finalizing, and `stop_persisted_session_terminals` stops
     the terminals, as before this PRD.
8. **Status model.** No new `SessionStatus`, field or event. While held the session is
   `running` with the activity `Idle, waiting for terminal term-… (label)` (or `Idle,
   waiting for N terminals: …`). `_WorkerReport.holding` takes precedence over the
   last report line in the heartbeat and is written to the record at once. The hub's
   row, `agents list`, `agents status` and the record's JSON show it; the hub's peek
   pane shows the agent's last report line, as for any running session. Older stores
   and older readers see an ordinary `running` record with a different activity
   string. A held worker keeps its worker slot (`max_workers`) while it waits: it is
   a live process.
9. **Heartbeat, lease, stale detection.** Unchanged and correct: the heartbeat task
   runs for the whole life of `run_worker`, the owner lease belongs to the live
   process, and the record is `running`, so a held worker is neither stale nor
   complete. The notification `agent_finished` fires when the session finalizes, not
   when the agent first goes idle.
10. **Operator input.** A message the operator (or another session, COMM-05) sends to
    a held session is answered while it waits (`_serve_idle_inputs`): the inbox entry
    is claimed and run as a turn, as at the end of any turn. Without that, the
    message would sit until the hold ended.
11. **Receipts.** The notice source and `bind_terminal_hold()` are bound only when the
    hold is enabled and the session has a journaled conversation and an enabled
    terminal manager. Then `turn_announces_terminals` is true and the receipt
    promises the notice. With the hold off (or no manager) nothing is bound and the
    receipt keeps the PRD-270 wording "No completion notice is delivered in this
    context. Call wait_terminal …". `completion_guidance` gains `worker` (default
    false) and the tool context gains `terminal_worker`; they change only a
    service's sentence.
12. **Workflows.** A worker that runs a workflow holds after the workflow completes
    too, and the wake is a direct turn, as the TUI's wake is after a workflow. A
    workflow that fails or is cancelled does not hold.

### Suppression and idempotency (unchanged from COMM-02)

A terminal the agent waited on is observed and not announced; the id
`terminal:<id>:<final state>` is looked up in the journal before a notice is made, so
a restart between the end of the process and the delivery delivers once; the output
tail is the redacted, bounded, untrusted text COMM-02 composes (`terminal_notice`).

## Failure handling

- A wake that raises (provider failure, wall timeout) fails the session exactly as the
  first turn would: `failed`, `irrecoverable_error`, terminals stopped by the
  finalizer.
- A conversation that cannot take a message (tool history recovery) declines the wake;
  the hold ends as `expired` with that reason and the terminals are stopped and noted.
- A session deleted or hard-removed from the store while held: `_owns_session` is
  false, the hold ends as `lost`.
- A worker killed mid-hold (SIGTERM, crash): the session is recovered as for any dead
  worker, and the terminals are stopped by `stop_persisted_session_terminals` or marked
  `orphaned` by the next manager, and announced once.

## Acceptance criteria

1. An agent starts a command with `background: true` and ends its turn: the worker does
   not finalize, does not stop the command, and the record is `running` with the
   activity `Idle, waiting for terminal <id> (<label>)`.
2. When the command ends, exactly one more turn runs, whose request holds exactly one
   terminal notice with the outcome and the output tail; the worker then finalizes
   `completed`, and the command's state is `exited`, not `stopped`.
3. Cancelling the session while it holds stops the terminal and finalizes without
   waking the agent, and the session is `cancelled`.
4. With `terminal_hold_max_s = 1` and a command that never ends, the worker stops the
   command, notes it in the conversation, and finishes `completed` with the exit
   reason `terminal_hold_expired`.
5. A service does not hold the worker, and its receipt says it ends with the session.
6. A terminal the agent waited on is neither held for nor announced.
7. With `terminal_hold_enabled = false` the worker finishes with the turn, stops its
   terminal, and the receipt says to call `wait_terminal`.
8. A message sent to the held session is answered before the terminal ends.
9. The three settings are validated (type, range, no unbounded value), load from the
   config file and `--set` overrides, and appear in the generated config template.
10. A store written before this PRD loads, and lists next to a held session.

## Verification

Traceability. With the hold forced off (the code as it was), five of the eight
integration tests fail: the hold, the cancel, the expiry, the service and the
message tests. The other three (a terminal the agent waited for, the switch turned
off, an old record) are regression guards and pass on both.

| Criterion | Test |
|---|---|
| 1, 2 | `tests/integration/test_worker_terminal_hold.py::test_the_worker_holds_for_the_terminal_and_wakes_the_agent_when_it_ends` (real `run_worker`, the production session builder, a real subprocess, a scripted provider; the terminal waits on a gate file, so nothing depends on timing) |
| 3 | `…::test_a_cancelled_session_stops_the_terminal_and_finalizes_promptly` |
| 4 | `…::test_a_hold_that_runs_out_stops_the_terminal_and_says_so` |
| 5 | `…::test_a_service_does_not_hold_the_worker_open`; `tests/unit/test_terminal_hold.py::test_only_a_running_one_shot_terminal_of_the_session_holds_it`, `::test_a_session_with_only_a_service_is_released_at_once`, `::test_a_held_sessions_service_receipt_says_it_ends_with_the_session` |
| 6 | `…::test_a_terminal_the_agent_waited_for_is_not_announced_and_does_not_hold`; unit `::test_a_terminal_the_agent_waited_for_is_not_announced_again` |
| 7 | `…::test_a_worker_with_the_hold_turned_off_finishes_and_tells_the_agent_to_wait`; unit `::test_a_workers_tool_context_promises_a_notice_only_when_the_hold_is_bound` |
| 8 | `…::test_a_message_sent_to_the_held_session_is_answered_before_its_terminal_ends`; unit `::test_a_message_the_operator_sends_while_the_session_waits_is_served` |
| 9 | unit `::test_the_hold_settings_default_to_on_and_bounded`, `::test_the_hold_settings_are_validated`, `::test_the_hold_settings_load_from_config_and_overrides`; `tests/unit/test_settings_have_readers.py` |
| 10 | `…::test_a_record_written_before_the_hold_loads_and_lists_next_to_a_held_one` |
| Loop bounds | unit `::test_the_hold_expires_at_the_idle_limit_and_says_why`, `::test_the_workers_wall_timeout_bounds_the_hold`, `::test_the_number_of_wakes_is_bounded`, `::test_a_wake_that_cannot_deliver_ends_the_hold_instead_of_spinning`, `::test_a_stopped_session_ends_the_hold_at_once_and_leaves_the_terminal_to_the_finalizer` |
| Wake | unit `::test_a_wake_key_names_the_set_of_notices_not_their_order`, `::test_a_session_turn_boundary_reports_the_terminal_notices_it_delivered`, `::test_a_terminal_that_ended_before_the_hold_began_is_still_announced`, `::test_an_expired_hold_stops_the_terminals_and_leaves_a_note_for_the_agent` |

The existing suites that exercise the worker, the notices and the wake were run
unchanged apart from the one assertion that listed only worker ids as delivered
(`test_a_headless_turn_boundary_delivers_a_finished_terminal`).

## What shipped (1.0.0)

| Piece | Where |
|---|---|
| The decisions, the loop, the stop-and-note on expiry, the worker's notice source | `background/terminal_hold.py` (new) |
| The hold around finalization, `_owns_session`, `_announce_hold`, `_wake_for_terminals`, `_serve_idle_inputs`, `_direct_turn_outcome`; `_run_direct_turn(wake_key=…)` returns whether a turn ran; `_WorkerReport.holding` | `background/worker.py` |
| `terminal_hold_enabled`, `terminal_hold_max_s`, `terminal_hold_max_wakes`, validated | `background/settings.py`, `config_template.py` |
| `completion_guidance(worker=…)`, `TerminalManager.start(worker=…)` | `background/terminals.py` |
| `bind_terminal_hold`, `turn_holds_for_terminals` | `runners/agent_turn_context.py` |
| `terminal_worker` in the tool context and the exec tools | `tools/exec/agent_tools.py`, `tools/exec/__init__.py` |
| `wake_turn_key` (replaces the TUI's and the phase host's inline hash); `deliver_session_background_notices` returns every delivered id | `subagents/delivery.py`, `runners/tui_session.py`, `runners/workflow_phase_subagents.py` |

Docs: `docs/guides/command-execution.md`, `docs/guides/background-sessions.md`,
`docs/reference/cli.md`, `docs/reference/storage.md`,
`architecture/11-background-sessions-and-terminals.md`, `llms-full.txt`.

## Risks

- **A held worker occupies a worker slot** (`max_workers`) while it waits, up to the
  idle limit. A project that runs many detached agents that each start a long command
  can fill its slots with idle workers. The mitigation is the limit and the switch.
- **A command meant to be a service but started as a one-shot** holds the worker for up
  to the idle limit. The receipt for a one-shot says it is waited for, and the
  `lifecycle: "service"` option is what the agent should have used.
- **A worker now binds a notice source for its turns** when the hold is on, so a
  finished terminal is also delivered at a tool boundary inside a worker's turn, and
  so are the other notices that source reads (finished background pools, parent
  updates). A worker does not start background pools today (no task owner is bound),
  so in practice only terminals reach it.
- **Not verified:** a live model's behaviour on a wake (the tests prove what the
  provider is sent, not what a given model does with it); a real SIGTERM cancel of a
  separate worker process while holding (the in-process test drives the record's
  `CANCELLING` transition, the first step of `BackgroundSupervisor.cancel`, and the
  SIGTERM path is unchanged code); hub rendering beyond the activity string.
