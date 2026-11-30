# 11 — Background sessions, hosted sessions and owned terminals

Three different things are called "background" in agenthicc. They are separate
components.

| Thing | What it is | Module |
|---|---|---|
| Background session | A whole session running detached from a terminal | `background/` |
| Background subagent pool | Workers of one session that the parent does not wait on | `subagents/` ([08](08-subagents-and-worktrees.md)) |
| Background terminal | One command of one session that the agent does not wait on | `background/terminals.py` |

## Background sessions

The `background` package owns job lifecycle, worker supervision and the agents
hub's service layer. It delegates session construction and execution to the
existing runners and the workflow registry.

```mermaid
flowchart TD
    U["/background, agenthicc agents, a schedule, a goal run"] --> SUP["BackgroundSupervisor"]
    SUP -->|admission, queue, dispatch| ST["BackgroundStore (append-only events)"]
    SUP -->|spawns| W["worker process (background/worker.py)"]
    W --> RUN["headless session + AgentTurnRunner"]
    W -->|approval, question| IN["BackgroundInteractionInbox"]
    U2["operator"] -->|answers| IN
    U2 -->|input| II["BackgroundInputInbox"]
    II --> W
    W -->|transition| NO["notifications outbox"]
    ST --> IX["derived SQLite index"]
    IX --> HUB["agents hub (TUI) / agenthicc agents"]
```

| Module | Role |
|---|---|
| `supervisor.py` | Local worker supervisor: admission, the queue, dispatch, fairness |
| `worker.py` | The detached worker entry point; a thin adapter around the headless runners |
| `store.py` | Append-only lifecycle storage: the authoritative record |
| `index.py` | A derived SQLite index of the registry, for listing and search |
| `model.py`, `queue.py`, `settings.py` | Lifecycle models, pure queue policy, configuration |
| `inbox.py` | Durable operator inbox for approvals and questions |
| `input_inbox.py` | Durable, owner-fenced input queue for a live background session |
| `notifications.py` | Durable, privacy-filtered notifications of transitions |
| `session_messages.py` | One session writing to another session's live input |
| `attention.py`, `watch.py` | Cross-process presence and change notification |
| `maintenance.py`, `recovery.py`, `deletion.py` | Due-driven maintenance, recovery arbitration, deletion |
| `integration.py` | The foreground `/background` handoff |
| `agents_service.py` | Bounded async services for the agents hub |
| `hosted_runtime.py` | Projects a hosted interactive runtime through the control plane |

The store is the truth and the index is derived: losing the index loses
nothing.

## Hosted interactive sessions

When background sessions are enabled, an interactive session can run as a
hosted runtime with a terminal attached to it, so the terminal can detach and
reattach while the session keeps running.

| Module | Role |
|---|---|
| `runners/hosted_session.py` | Starts the runtime and attaches a local terminal client |
| `runners/hosted_view.py` | The terminal view and the controller's lifetime |
| `runners/hosted_transport.py` | Authenticated local controller transport |
| `background/hosted_runtime.py` | Makes the hosted runtime visible to the background control plane |

The session inside is still a `TUISession`. Hosting changes where its frames
go, not how it runs turns.

## The session service

`session_service/` is a client-neutral view of sessions for clients that are
not the TUI.

| Module | Role |
|---|---|
| `models.py` | Client-neutral session contracts |
| `service.py` | The coordinator, and the projection of kernel events to session events |
| `store.py` | Durable event storage |
| `transport.py` | A local, authenticated HTTP/SSE adapter |
| `clients.py` | Adapters for in-process, web and IDE consumers |

It subscribes to the kernel's event stream; it does not run turns.

## Owned terminals

`background/terminals.py` manages subprocesses that agenthicc itself created.
It never inspects or attaches to other host processes.

- **`TerminalManager`** belongs to one session. Each terminal gets a new process
  group, a durable `TerminalRecord` and a bounded, redacted output buffer.
- **Two ways in.** `start()` runs a command in the background from the
  beginning. `adopt()` takes over a process a foreground tool call started,
  when the user presses Ctrl+B.
- **Lifecycle states.** `starting`, `running`, `stopping`, then one of `exited`,
  `failed`, `timed_out`, `cancelled`, `stopped`, `orphaned`, or, for a start
  that never produced a process, `rejected` and `spawn_failed`.
- **Control is by ownership.** A live runtime entry created by this manager
  can be signalled. A record left active by a previous process is marked
  `orphaned`: its process is never reattached, and nothing is signalled when the
  session resumes. `stop_orphan()` signals an orphan's process group only on
  request, and only while a process with the recorded PID also has the start
  identity recorded at launch (`process_start_token`), so PID reuse cannot
  become a way to kill an arbitrary process. `orphan_liveness()` reports
  `alive`, `gone` or `unverified`.
- **Services.** A `service` terminal can carry a readiness probe (URL, TCP or
  an output marker).
- **Completion.** `unannounced_finished()` lists terminals that ended and that
  the agent has not read; the notice path in `subagents/delivery.py` announces
  them. `observe()` marks one as read.

The manager is bound to a turn through a `ContextVar`, like the workspace
policy. The exec tools read it from there.

### A worker holds open for its terminals and pools (COMM-06, SUBAGENT-35)

A detached worker used to finalize when its agent's turn ended, and
`_close_headless_session` stops every terminal. `background/idle_hold.py` and
`run_worker` now keep it alive while the agent still has a running one-shot
terminal or a subagent pool it started in the background. One hold covers both
kinds of work, with one set of bounds:

- `held_work()` is the decision: `IdleWork(terminals, pools)`. A terminal holds when it
  is active, `lifecycle != "service"` and owned by this manager's session
  (`held_terminals()`). A pool holds when it is in the session's
  `PoolContinuationRegistry`, `backgrounded`, not finished and not owned by a workflow
  phase (`held_pools()`).
- `hold_open()` is the loop. It subscribes once to `TerminalManager.changed`, and waits on
  that signal and on the pools' own tasks (`asyncio.wait`, first completed), so a terminal
  or a pool that ends wakes it at once. It also looks at the session record, the clock and
  the notices every `HOLD_POLL_S` (1 s), which is how a cancelled session ends the hold and
  how a pool's finished worker, a question or a parent message (no signal) is noticed. Any
  pending notice starts a wake turn.
- **The wake is the interactive one.** The worker binds the same
  `JournalNoticeSource` the TUI session builds (`worker_notice_source`; it no longer needs
  a terminal manager), so a terminal or a pool is announced at a tool boundary or by a
  wake turn under the same message ids (`terminal:<id>:<final state>` for a terminal, the
  journaled worker result's own id for a pool). The wake turn is `_run_direct_turn(wake_key=…)`:
  `deliver_session_background_notices` puts the notices (messages, questions, terminals,
  finished pools) into the journal and memory, then
  `_run_agent_turn("", subagent_wake_key=wake_turn_key(ids))` runs on them, as
  `TUISession` does for a worker wake.
- **Pools are non-blocking in a worker only because it can wait for them.** The worker
  binds the notice source, `bind_idle_hold` and a `SupervisedTasks` owner
  (`bind_background_task_owner(interactive=False)`) together, and only with the hold on.
  `resolve_spawn_mode` then yields `background` unless the operator set
  `subagents.spawn_mode = "foreground"`, which the worker now honours because
  `_run_direct_turn` passes `agent_config`. With `idle_hold_enabled = false` nothing is
  bound, and `spawn_subagents` blocks the turn as before. `--headless` binds nothing, so
  its pools stay foreground.
- **Receipts.** The source being bound makes `turn_announces_terminals` true, and
  `bind_idle_hold` makes `turn_holds_open` true, which changes only a terminal
  service's wording (it ends with the session). The spawn tool's description, the
  `BACKGROUND_PROMPT` and the pool receipt all read `current_spawn_mode`, so they promise a
  wake only where the hold will deliver it.
- **Record.** The session stays `running`. The activity is `Idle, waiting for terminal …`,
  `Idle, waiting for subagent pool …`, or both (`_WorkerReport.holding`, written at once
  and on every heartbeat). There is no new status. A hold that runs out stops the terminals
  and cancels the pools (`stop_held`), writes a conversation note for each
  (`deliver_hold_expiry`), and finalizes `completed` with
  `worker_exit_reason = idle_hold_expired`. Cancel and delete end the hold through
  `_owns_session`; finalization closes the pool owner before the session
  (`SupervisedTasks.aclose`), so no pool task outlives the processor that journals it; the
  supervisor's SIGTERM and `stop_persisted_session_terminals` stop the terminals as before
  and the journal recovers a pool the process left (PRD-279).
- The heartbeat task, the owner lease and the worker slot are unchanged: the process
  is alive, so nothing about it looks dead or complete.

Bounds are `[background] idle_hold_max_s`, `idle_hold_max_wakes` and the
worker's own `wall_timeout_s`; `--headless` runs do not hold (they have no session
record, heartbeat or operator surface, so a hold there could be neither seen nor ended).

## Links

- `background` imports `runners`, `tools`, `tui`, `reactive` and `cli` at module
  level.
- Imported at module level by `cli`, `tui`, `runners`, `workflows`,
  `worktrees`, `schedules` and `runs`.
- Guides: `docs/guides/background-sessions.md`,
  `docs/guides/session-service.md`, `docs/guides/command-execution.md`.
