---
title: "SUBAGENT-35: A background session stays alive for its subagent pools and wakes the agent when one finishes"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P2
issue: "#68 (SUBAGENT-20 proposal E15)"
related_prds:
  - COMM-06
  - SUBAGENT-16
  - SUBAGENT-19
  - SUBAGENT-20
  - SUBAGENT-31
  - PRD-270
  - PRD-279
---

# SUBAGENT-35 — A background session stays alive for its subagent pools and wakes the agent when one finishes

Implements enhancement **E15** of the SUBAGENT-20 study (gap G15), tracked by GitHub
issue #68, which carries the owner's `should-implement` label. SUBAGENT-16 and
SUBAGENT-20 are no longer kept in this directory; they remain in git history
(SUBAGENT-20 at `eb8deff`). SUBAGENT-16 deferred this work in its non-goals:
"Wake support for headless, service-driven and background-session runners … is a
follow-up".

The prior work this builds on is COMM-06, which made a background session stay
alive, idle, for the terminals its agent started and wake the agent when one ends.
This PRD does **not** add a second mechanism. It makes that hold cover subagent
pools as well, renames what had "terminal" in its name, and answers the questions
the issue left open.

## Problem

The issue asks: "decide whether headless and background sessions should stay alive
for outstanding pools and run a wake turn", and warns that "a headless run would
have to stay open for unfinished work: how long, and what of a pool that never
ends?".

In the terminal UI a pool the agent starts does not block the agent. `spawn_subagents`
returns a `running` receipt, the agent keeps working or ends its turn, and the runtime
resumes it with a notice when the pool finishes. A background session (`--detach`,
`/background`, `agents resume`, a schedule, `/loop`, a run) gets none of that: its
agent's `spawn_subagents` blocks the turn until the whole pool is done, so the agent
cannot do anything else while workers run, and no worker's result can reach it
separately. The operator's `subagents.spawn_mode = "background"` (the default) means
nothing there.

## Current behaviour and diagnosis

Read from the code at `7517b1ab` (the merge of PR #96, after COMM-06's PR #97).

1. **A pool is background only where the turn can wait for it.**
   `subagents/spawn_mode.py::resolve_spawn_mode` returns `background` only when the
   turn binds a task owner (`current_background_task_owner()`), a journal and a notice
   source, and the operator's `spawn_mode` is `background`. The interactive session
   binds the owner and the source for a direct turn. A worker bound neither before
   COMM-06, and bound only the source after it, so `spawn_subagents` resolved to
   `foreground` in every background session.
2. **So the pool is not orphaned today; it is blocking.** The issue's premise ("a
   background session whose agent ended its turn with workers still running just
   finalizes") describes what *would* happen if a worker simply bound an owner and did
   nothing else. Today the foreground tool call keeps the turn open until the pool
   finishes, and a failed or cancelled turn cancels it. This PRD is therefore a
   capability (a non-blocking pool for a background session), and the hold is what
   makes that capability safe.
3. **The hold wakes only for terminals.** `background/terminal_hold.py` (COMM-06)
   waits on `TerminalManager.changed` and wakes on a `terminal` notice only. A pool
   has no such signal, its results are journal rows, and `deliver_session_background_notices`
   (the wake turn's delivery) did not deliver a worker's question and did not consult
   the pool registry, so it could deliver a pool's last result while the pool still
   cleaned up.
4. **A worker ignores the operator's `[subagents]` settings.**
   `background/worker.py::_run_direct_turn` did not pass `agent_config`, while the
   interactive turn passes `ctx.cfg`. `agent_turn.py` reads the subagent settings from
   `agent_config`, so a worker spawned with `SubagentSettings()` defaults whatever the
   operator wrote (`spawn_mode`, `on_clarification`, depth tiers, default and allowed
   models, provider profiles). Without a fix, `spawn_mode = "foreground"` could not
   turn the new behaviour off in a worker.
5. **Every non-interactive runner except `--headless` is a worker.** Detached and
   resumed sessions, schedules (`schedules/scheduler.py`), runs (`runs/manager.py`) and
   `/loop` all start `background/worker.py::run_worker` through `BackgroundSupervisor`.
   `runners/headless.py` is the only other runner: it reads stdin, writes JSON lines,
   has no session record, no heartbeat and no operator surface, and binds no owner or
   notice source, so its pools are foreground.
6. **The interactive wake** is `TUISession._hint_subagent_activity` →
   `advance` → `_schedule_subagent_wake`: notices are claimed from the
   `JournalNoticeSource`, a turn key `subagent-wake:<sha256 of the sorted message ids>`
   (`delivery.wake_turn_key`) is derived, the notices are delivered into the journal and
   memory, and a turn runs on them. COMM-06's worker wake is the same path.

## Goals

1. A background session whose agent ended its turn while a pool it started in the
   background still runs **stays alive, idle**, shows what it waits for, and runs a wake
   turn when the pool's notice arrives. The same session finishes when nothing is left.
2. The agent's `spawn_subagents` in a background session is non-blocking exactly when
   the session can wait for the pool, and blocking otherwise, and the receipt, the tool
   description and the system prompt say which, truthfully.
3. One hold, one bound, one set of settings for terminals and pools. No second
   mechanism, no parallel settings.
4. Every wait is bounded, an operator can end it, and what a bound does to a pool is
   defined.
5. A decision for `--headless`, with its reason.

## Non-goals

- **`--headless` runs.** Decided below (Decision 6).
- **A pool owned by a workflow phase.** `workflows/` and phase transitions are not
  touched: a phase-owned pool is excluded from the hold, workflow turns stay
  foreground, and a phase still advances only through its transition tool.
- **Reattaching to a pool after the worker's process died.** A pool the dead process
  left is recovered and announced once as interrupted (PRD-279), as for any dead worker.
- **A new session status, store field or event.**
- **Changing the notice text, its untrusted framing or the idempotent message ids.** The
  pool notice carries no worker text; the result is read with `collect_subagent_results`.
- **A hidden corrective turn.** The wake is a turn the runtime starts to deliver a
  durable, runtime-authored notice of an observed event, which is what the interactive
  wake does. It never starts to coax a worker (CLAUDE.md, "Changing subagents").

## Decisions

1. **What counts as an outstanding pool.** A pool in the session's own
   `PoolContinuationRegistry` whose handle is `backgrounded`, whose task has not ended,
   and which no workflow phase owns (`held_pools`). A pool that is still a foreground
   tool call is not one (its parent turn is the waiter), and neither is a finished pool
   (its notice is pending, which the hold delivers). The registry belongs to the session,
   so another session's pool never holds this one.
2. **One shared hold.** `background/terminal_hold.py` becomes
   `background/idle_hold.py`, and the hold's work is `IdleWork(terminals, pools)`
   (`held_work`). `hold_open` takes the terminal manager (which may be absent) and the
   pool registry, wakes on any notice the interactive source would deliver (worker,
   question, parent message, terminal), and ends as `released`, `expired` or `lost` as
   before. The worker has one `_hold_for_idle_work`, one wake callback and one idle
   announcement.
3. **How the loop waits.** A terminal is noticed through the manager's change signal, as
   before. A pool is noticed through its own task: the wait is
   `asyncio.wait({change signal, *pool tasks}, FIRST_COMPLETED, timeout)`, so the loop is
   woken the instant a pool's task ends and the registry's single-slot callbacks, which
   the interactive session owns, are not touched. A worker of a pool that finished while
   the pool runs, a question, and a parent message have no signal; the loop's existing
   look every `HOLD_POLL_S` (1 s) finds them, which is the interactive session's own
   reconcile interval.
4. **When a pool is background in a worker.** The worker binds, for every turn, the
   notice source (COMM-06), the idle-hold marker, and now a `SupervisedTasks` owner
   (`bind_background_task_owner(..., interactive=False)`) **only when the hold is on**.
   `resolve_spawn_mode` then returns `background` unless the operator set
   `subagents.spawn_mode = "foreground"`, and the worker applies that setting now
   (finding 4). With `idle_hold_enabled = false` nothing is bound, the pool stays a
   foreground call, and the BACKGROUND prompt, the tool description and the receipt are
   the foreground ones. The notice source no longer needs a terminal manager: a session
   with terminals turned off still holds for pools.
   `interactive=False` makes `subagents.on_clarification` default to `fail`, as for every
   non-terminal runner: a worker's `ask_parent` is refused unless the operator chose
   `queue`, in which case the question is a notice and the agent answers it on a wake.
5. **The bounds, and what of a pool that never ends.** The COMM-06 bounds are the pool's
   bounds; the settings are renamed because they no longer concern terminals alone:

   | Bound | Setting | Default | Range |
   |---|---|---|---|
   | Idle wait for the next terminal or pool to finish | `[background] idle_hold_max_s` (was `terminal_hold_max_s`) | `3600` s | 1 to 604800; zero is refused |
   | Wake turns for finished terminals and pools | `[background] idle_hold_max_wakes` (was `terminal_hold_max_wakes`) | `50` | 1 to 10000 |
   | The worker's wall timeout | `[background] wall_timeout_s`, when set | none | the hold never outlasts it, a wake runs under what is left of it |
   | Switch | `[background] idle_hold_enabled` (was `terminal_hold_enabled`) | `true` | off: finish with the turn, pools foreground |

   The old names are refused by `BackgroundSettings.from_mapping` with "was replaced by"
   (the pattern `subagents.background_enabled` set), not ignored and not aliased. A
   hold's idle period restarts at a wake or an operator message, as before. When a bound
   runs out the session:
   - **cancels the pools**: `SubagentPool.request_pool_stop(mode="abort", source="background_hold")`
     for each, waits up to 30 s for the pool's task, then cancels the task;
   - **stops the terminals**, as COMM-06;
   - **writes a note** per pool (`subagent-pool-hold-expired:<pool id>`, source
     `subagent_worker`) saying which pool was stopped and why, and pointing at
     `collect_subagent_results` for what finished before the stop; the finished workers'
     own notices are delivered the ordinary way;
   - finishes `completed` with `worker_exit_reason = idle_hold_expired` (was
     `terminal_hold_expired`) and an activity such as "Turn complete; stopped subagent
     pool 1a2b3c4d because it had waited 3600 seconds for a subagent pool to finish
     (background.idle_hold_max_s)".

   SUBAGENT-31 removed every time cap on a pool and a worker; this limit is not one. It
   bounds how long a background session holds a worker slot idle, which COMM-06 required
   for a terminal and which a pool shares. A pool that legitimately runs longer than the
   limit is stopped when it runs out, and the agent is told; the operator raises
   `idle_hold_max_s` (up to a week). See Risks.
6. **`--headless` stays foreground, with the same reasoning COMM-06 used.** The runner is
   attached to a caller's stdin and stdout: the run ends when the caller closes its input
   and every result it expects is on the stream. It has no session record, no heartbeat,
   no `agents list` row and no way for an operator to see that it is idle or to cancel it.
   Holding it open for an hour with none of those, for a caller that may have gone, is
   the wrong default, and the foreground pool loses nothing: the call returns the whole
   result inline and a cancelled run cancels the pool. A JSON-lines `subagent_completed`
   event and a synthetic turn would need a protocol decision for callers (what a caller
   sends to wake or end it); that stays a proposal. The runner is unchanged, and a unit
   test pins that a runner that binds no owner resolves to `foreground`.
7. **Status visibility.** No new status, field or event. The held session is `running`
   with the activity `Idle, waiting for subagent pool 1a2b3c4d (2 workers)`,
   `Idle, waiting for 3 subagent pools: …`, or, with a terminal too,
   `Idle, waiting for terminal term-ab12 (build) and subagent pool 1a2b3c4d (2 workers)`.
   Pools show their first eight characters, as the pool notices do. A held worker keeps
   its slot and its heartbeat. An older store has nothing new in it.
8. **Receipts and descriptions stay true in each context.** They already derive from
   `current_spawn_mode`, evaluated in the turn the worker binds: the foreground
   description, no BACKGROUND prompt and an inline result when nothing is bound
   (hold off, `spawn_mode = "foreground"`, workflow phase, `--headless`); the
   non-blocking description, the prompt, and a receipt that says "You will be resumed
   automatically when the pool finishes" only when the hold is on. A terminal's receipt
   keeps COMM-06's wording.
9. **Policy.** The wake changes nothing a child may do. The pool a worker starts uses
   the worker session's own policy snapshot and the types' own narrowing, and a nested
   pool may only restrict its parent, as in every session.
10. **Finalization.** `run_worker` closes the pool owner before the session
    (`SupervisedTasks.aclose(timeout=0.0)`), so a pool never outlives the processor that
    journals its results: a failed, timed-out, cancelled or hold-expired session cancels
    what still runs. A SIGTERM ends the process, and what the journal holds is recovered
    as for any dead worker (the pool is announced once as interrupted, PRD-279).

## Design

### Where the change is

| Piece | Where |
|---|---|
| The loop, the two kinds of work, the stop and the note | `background/idle_hold.py` (renamed; `IdleWork`, `held_pools`, `held_work`, `hold_open(manager, registry, source, …)`, `stop_held(manager, registry)`, `deliver_hold_expiry(session, stopped, reason)`) |
| The worker's hold, its owner and its finalization | `background/worker.py` (`_hold_for_idle_work`, `_wake_for_idle_work`, `pool_tasks`, `agent_config=cfg`) |
| Settings, validated, old names refused | `background/settings.py`, `config_template.py` |
| The marker the receipts read | `runners/agent_turn_context.py` (`bind_idle_hold`, `turn_holds_open`) |
| Delivery at the wake: questions, the registry | `subagents/delivery.py` (`deliver_session_background_notices`) |

`pool.py` is not touched.

### The wake

The wake is COMM-06's: `_run_direct_turn(session, request, wake_key=…)` delivers every
pending notice into the journal and memory, then runs the provider on them under the key
`wake_turn_key(message ids)`. One wake delivers everything pending, so workers that
finish together share it. A pool of N workers that finish apart can cost up to N wakes,
as in the terminal UI; `idle_hold_max_wakes` bounds that. A wake that could deliver
nothing ends the hold as `expired`, never a spin.

### Failure behaviour

- A wake that raises fails the session like the first turn would; finalization cancels
  the pools.
- A cancelled or deleted session ends the hold as `lost` and finalizes `cancelled` at once;
  the pools are cancelled by the owner's close, and the agent is not woken.
- A conversation that cannot take a message (tool-history recovery) declines the wake; the
  hold expires, the pools are cancelled and the note is only written if the conversation
  can take it.
- A pool whose task ends with no notice (it failed before journaling a result) releases
  the hold; there is nothing to deliver.

## Acceptance criteria and evidence

1. An agent starts a pool and ends its turn: the worker does not finalize, does not cancel
   the pool, and the record is `running` with `Idle, waiting for subagent pool …`.
2. When the pool ends, exactly one more turn runs, whose request holds exactly one notice;
   the agent collects the result; the worker finalizes `completed`.
3. Cancelling the session while it holds cancels the pool and finalizes without waking the
   agent.
4. With `idle_hold_max_s = 1` and a pool that never ends, the worker cancels the pool,
   notes it, and finishes `completed` with `idle_hold_expired`.
5. A pool and a terminal hold the session together; each ends with its own wake.
6. With the hold off, or `subagents.spawn_mode = "foreground"`, the pool blocks the turn
   and nothing is held or woken.
7. A failed turn cancels a pool it left running.
8. `--headless` and any runner that binds no owner resolve to `foreground`.
9. The settings are validated, load from the config file and `--set`, appear in the
   template, and the old names are refused.
10. A store written before this change loads and lists next to a held session (no field
    was added).

| Criterion | Test |
|---|---|
| 1, 2 | `tests/integration/test_worker_idle_hold.py::test_the_worker_holds_for_its_pool_and_wakes_the_agent_when_it_finishes` (real `run_worker`, the production session builder, a real pool, a scripted provider; the worker waits on an event the test sets) |
| 3 | `…::test_a_cancelled_session_stops_its_pool_and_finalizes_without_waking_the_agent` |
| 4 | `…::test_a_hold_that_runs_out_cancels_the_pool_and_says_so` |
| 5 | `…::test_a_pool_and_a_terminal_hold_the_session_together`; unit `::test_a_pool_and_a_terminal_hold_the_session_until_both_are_done` |
| 6 | `…::test_a_worker_that_does_not_hold_runs_its_pool_in_the_turn_as_before` (both settings) |
| 7 | `…::test_a_worker_that_failed_its_turn_cancels_a_pool_it_left_running` |
| 8 | unit `::test_pools_are_background_only_where_the_session_binds_a_way_to_wait_for_them` |
| 9 | unit `::test_one_hold_has_one_set_of_settings_and_the_old_names_are_refused`, the COMM-06 settings tests under their new names |
| 10 | `…::test_a_record_written_before_the_hold_loads_and_lists_next_to_a_held_one` |
| Decisions 1, 3, 7 | unit `::test_only_a_running_background_pool_of_the_session_holds_it`, `::test_the_activity_names_the_pools_and_the_terminals_together`, `::test_the_hold_waits_for_the_pool_and_wakes_once_when_it_ends` (poll timer set to 600 s), `::test_a_pool_that_ended_before_the_hold_began_is_still_announced`, `::test_a_pool_that_is_still_a_foreground_call_does_not_hold_the_session` |
| Bounds | unit `::test_the_idle_limit_names_the_pool_that_never_ends`, `::test_a_stopped_session_ends_the_pool_hold_at_once`, `::test_an_expired_hold_cancels_the_pools_and_leaves_a_note_for_the_agent`, plus COMM-06's wake-limit and wall-timeout tests |
| Delivery | unit `::test_a_session_turn_boundary_delivers_a_finished_pool_only_when_its_task_ended`, `::test_a_worker_notice_source_does_not_need_terminals` |

Failing first: with the worker's owner binding and the hold's pool handling removed, the
pool hold, cancel, expiry, together and failed-turn tests fail (the first hangs on a
foreground call, as it did when written before the change); the hold-off and
foreground-setting tests and the old-store test are regression guards and pass on both.

## Documentation

`docs/guides/subagents.md` (background pools in a background session; foreground list),
`docs/guides/background-sessions.md` and `docs/guides/command-execution.md` (the hold's
title and settings), `docs/reference/cli.md`, `docs/reference/storage.md` (the renamed
limits), `architecture/08-subagents-and-worktrees.md`,
`architecture/11-background-sessions-and-terminals.md`, `llms-full.txt`. COMM-06 and
`prds/README.md` point here.

## Risks

- **The default idle limit is an hour, and SUBAGENT-31 removed the caps on pools.** A
  background session's pool that legitimately runs longer is cancelled at the limit. The
  limit is the operator's to raise (a week at most), and "no unbounded hold" is a COMM-06
  rule this PRD kept. If the owner prefers the limit to restart on worker progress, that
  is a change to `hold_open`'s idle clock and needs its own bound (a progress signal that a
  looping worker could feed forever is what an unbounded hold is).
- **A background session's pools are now non-blocking by default.** A detached agent that
  used to receive a pool's aggregate inline now receives a receipt, ends its turn, and is
  woken to collect. The operator's `subagents.spawn_mode = "foreground"` and
  `idle_hold_enabled = false` restore the blocking call, and the prompt tells the model
  which it has.
- **A worker now applies the operator's `[subagents]` settings** (finding 4). A project
  that set depth tiers, models or provider profiles saw them ignored in background
  sessions and will now see them applied.
- **A held worker keeps a worker slot** (`max_workers`) while it waits, as COMM-06 said.
- **Wake cost.** A pool of N workers can wake the agent N times (workers that finish apart).
  `idle_hold_max_wakes` (50) bounds it.
- **Not verified:** a live model's behaviour on a wake; a real SIGTERM cancel of a separate
  worker process while holding (the in-process test drives the record's `CANCELLING`
  transition, the first step of `BackgroundSupervisor.cancel`).
