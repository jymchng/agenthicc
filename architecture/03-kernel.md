# 03 — Kernel

The kernel is the event-sourced domain model. It is small (about 1,300 lines in
five files) and everything durable about a session's domain state passes
through it.

## The four modules

| Module | Contents |
|---|---|
| `kernel/state.py` | Frozen dataclasses: `AppState` and what it holds, with copy-on-write helpers |
| `kernel/events.py` | `Event`, `Effect`, `EffectType`, the payload contracts, `PROJECTION_EVENT_TYPES`, `EVENT_SCHEMA_VERSIONS` |
| `kernel/reducer.py` | Pure handlers and the `_HANDLERS` registry; `root_reducer` |
| `kernel/processor.py` | `EventProcessor`: the queue, the run loop, the log writer, subscribers, effects |

## State

`AppState` holds:

| Field | Type | Meaning |
|---|---|---|
| `session_id`, `run_id` | `str` | Identity |
| `intents` | `dict[str, Intent]` | One per agent turn, with its status |
| `workflows` | `dict[str, Workflow]` | Live workflow runs and their nodes |
| `tools` | `dict[str, ToolRegistration]` | Registered tools |
| `workflow_frames` | `tuple[WorkflowFrameRecord, ...]` | The foreground workflow call stack |
| `policy` | `SecurityPolicy` | Ordered permission rules and a default action (`deny`) |
| `settings` | `SystemSettings` | Parallelism, snapshot cadence, log paths |
| `reload_generation` | `int` | Incremented when extension surfaces are republished |

It is frozen. A change is a new state returned by a reducer.

## Events

An event is a type name and a payload. Two kinds exist:

- **State events** have a handler in `_HANDLERS`: `IntentCreated`,
  `IntentStatusChanged`, `TurnToolSurfaceSelected`, the four
  `workflow_frame_*` / `workflow_return_delivered` stack events, the six
  `WorkflowRun*` / `WorkflowPhaseCompleted` events, `ToolRegistered` and
  `SessionReloaded`.
- **Projection events** are listed in `PROJECTION_EVENT_TYPES`. They notify
  subscribers and are persisted, but leave state unchanged: subagent lifecycle
  events, MCP server and catalog events, retry notices, `SkillUsed`,
  `WorkflowPhaseStarted`, `WorkflowCheckpointSaved`, authored-extension events.

An event type that is neither is rejected. The processor does not raise: it
counts the rejection and publishes a `KernelEventRejected` event naming the
refused event and the error.

## The processor

```mermaid
flowchart LR
    E["emit(event)"] --> Q["queue"]
    Q --> R["root_reducer(state, event)"]
    R -->|"new state, effects"| S["state"]
    R -->|raises| X["KernelEventRejected"]
    S --> L["event log (JSONL)"]
    S --> K["sinks"]
    S --> ER["event subscribers"]
    S --> SR["state subscribers"]
    S --> F["effects -> EffectExecutor"]
    S --> SN["snapshot every N events"]
```

- One consumer applies events in order. Many producers call `emit` or
  `emit_nowait`.
- `subscribe()` returns a queue of new states. `subscribe_events()` returns a
  queue of events. `add_sink()` registers a synchronous callback and returns its
  remover. A full subscriber queue drops and counts; it never blocks the loop.
- Effects run as supervised tasks through an `EffectExecutor`. The only
  implementation is `NoOpEffectExecutor`, and no session passes another, so the
  effects the reducer returns do nothing today (see
  [prds/ARCH-02](prds/ARCH-02-one-implementation-per-concept.md)).
- `drain()` waits for the queue to empty. Tests must start `run()` before
  emitting and await `drain()` before asserting.

## Who uses the kernel

| Consumer | Uses |
|---|---|
| `runners/agent_turn.py` | Emits the intent events and the tool-surface event for each turn |
| `runners/tui_session.py` | Emits workflow frame events; bridges kernel events into the TUI's conversation |
| `runners/headless.py` | Writes kernel events as JSON lines to stdout |
| `session_service/service.py` | Projects kernel events to client-neutral session events |
| `workflows/` runners | Emit workflow run and phase events |
| `subagents/` | Emit subagent lifecycle projection events |
| `runners/reload.py` | Emits `SessionReloaded` |
| `security.py` | Evaluates the kernel's `SecurityPolicy` |
| `config.py` | Translates configuration into kernel settings and policy |

The kernel imports only `supervised_tasks`. Nothing in it knows about the TUI,
tools or providers.

## Adding an event

`CLAUDE.md` gives the steps. In short: define the payload contract in
`kernel/events.py`, add a pure handler and register it in `_HANDLERS` (or add
the type to `PROJECTION_EVENT_TYPES` if it changes no state), test the reducer,
and update `llms-full.txt` and the storage docs when the event is public or
changes persistence.
