# 01 — System overview

## What runs

agenthicc is one Python process per session. The process is started by the
`agenthicc` command and takes one of four shapes:

| Shape | Started by | Owner module |
|---|---|---|
| Interactive terminal UI | `agenthicc` | `runners/tui_session.py` |
| Headless (stdin in, JSON lines out) | `agenthicc --headless`, `agenthicc workflows run` | `runners/headless.py` |
| Background worker (detached) | the background supervisor | `background/worker.py` |
| Hosted interactive runtime with an attached terminal client | `run_hosted_terminal` in `runners/hosted_session.py`, called from `runners/tui_session.py`; `agenthicc agents` attaches to one | `runners/hosted_view.py`, `runners/hosted_transport.py` |

All four build the same `SessionContext` (`runners/session_context.py`) and run
agent turns through the same `AgentTurnRunner` (`runners/agent_turn.py`). The
background worker's docstring states the rule: workers are thin adapters around
the headless session and turn runners and never implement a second tool or
workflow loop.

## The layers

```mermaid
flowchart LR
    subgraph Entry
        M["__main__"] --> P["cli.parser / cli.registry"]
    end
    subgraph Session["Session runtime (runners)"]
        SC["SessionContext"]
        TS["TUISession"]
        HL["headless runner"]
    end
    subgraph Work
        WR["workflow runners"]
        AT["AgentTurnRunner"]
        SP["SubagentPool"]
    end
    subgraph Capabilities
        TL["tools + gates"]
        MCP["MCP"]
    end
    subgraph State
        K["kernel EventProcessor"]
        J["ConversationJournal"]
        CS["tui ConversationStore"]
    end
    P --> TS & HL
    TS & HL --> SC
    TS --> WR
    HL --> WR
    TS --> AT
    WR --> AT
    AT --> SP
    SP --> AT
    AT --> TL
    TL --> MCP
    AT --> K
    AT --> J
    AT --> CS
    K --> CS
```

## Two state containers, on purpose

| | Kernel `AppState` | TUI `AppState` |
|---|---|---|
| Module | `kernel/state.py` | `tui/conversation_store.py` |
| Nature | Frozen dataclass, changed only by events through `root_reducer` | Mutable reactive state built from `Signal`s |
| Holds | Intents, workflows, registered tools, workflow frames, security policy, the reload generation | Input, overlays, the rendered conversation, metrics, the mode display, approvals, workflow progress |
| Durable | Yes: every event is appended to the session's event log | No: it is a projection, rebuilt from logs on resume |

They share a class name and nothing else. Do not import one in place of the
other. The bridge between them lives in `runners/tui_session.py`.

A third record sits beside both: the **conversation journal**
(`memory/journal.py`). It is the durable form of what the provider sees. The
kernel log records what happened in the domain; the journal records the exact
message list a model is sent. See
[09-memory-and-conversation.md](09-memory-and-conversation.md).

## One turn, end to end

1. The user submits text. `tui/input/unified_session.py` reads keys and the
   command bus delivers a `SendMessageCommand` to `TUISession`.
2. `TUISession.run_turn` picks the path. If the workflow stack has a selected
   workflow, the workflow's runner drives the turn; otherwise it is a direct
   agent turn.
3. `AgentTurnRunner` resolves the model, emits `IntentCreated` to the kernel,
   injects `@mention` content and skills, builds the agent and its tools, and
   starts the provider loop.
4. lauren-ai streams the model's response. A tool call passes through the hook
   chain (capability gate, approval gate, result contract) and runs.
5. At each tool boundary the runner commits tool results to the journaled
   memory, then delivers anything waiting: queued user input and runtime
   notices (a finished subagent, a finished background terminal).
6. The turn ends. The runner emits `IntentStatusChanged`, and `TUISession`
   advances: it starts the next queued message, or wakes for a pending notice.

Steps 3 to 5 are described in [05-agent-turn.md](05-agent-turn.md).

## Design rules that shape everything

These come from `CLAUDE.md` and are enforced by tests and reviews.

- The reducer is pure: no I/O, no awaiting, no mutation, no globals.
- A session owns and closes what it opens: its processor, workspace, journal,
  cache, MCP registry and background tasks.
- File access stays inside `WorkspaceView`. Network access passes the configured
  allow-list.
- A child agent's capability scope can only restrict its parent's.
- Tool results and conversation transitions stay serializable and replay-safe.
- Background work is owned: every component that starts a task holds it in a
  `SupervisedTasks` (`supervised_tasks.py`), so a failure is logged with its
  owner and the task cannot be garbage-collected mid-flight.
- Imports on the path to the first prompt are lazy. Many packages expose their
  public names lazily (`tools`, `memory`, `background`) so the first TUI frame
  does not load the whole runtime. A performance budget tests this.
