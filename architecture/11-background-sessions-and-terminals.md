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

## Links

- `background` imports `runners`, `tools`, `tui`, `reactive` and `cli` at module
  level.
- Imported at module level by `cli`, `tui`, `runners`, `workflows`,
  `worktrees`, `schedules` and `runs`.
- Guides: `docs/guides/background-sessions.md`,
  `docs/guides/session-service.md`, `docs/guides/command-execution.md`.
