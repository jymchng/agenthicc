# 10 — Terminal UI

The TUI is a reactive view over a session. It renders state; it does not own
domain state. It is the second largest package (about 40,000 lines), half of it
in `tui/workspace/`.

## Shape

```mermaid
flowchart TD
    K["keys"] --> TB["terminal backend (tui/terminal)"]
    TB --> UI["UnifiedInputSession (tui/input)"]
    UI -->|capability pipeline| CAP["capabilities, triggers, keymap actions"]
    CAP --> BUS["CommandBus (tui/runtime/commands.py)"]
    BUS --> TS["TUISession (runners)"]
    TS --> CS["ConversationStore + reactive AppState (Signals)"]
    KE["kernel events"] --> TS
    CS -->|signal change| FS["FrameScheduler"]
    FS --> WS["Workspace: the always-on Live region"]
    CS -->|conversation event| AP["ScrollBufferAppender -> console.print"]
    WS --> OV["overlays, dialogs, pickers, agents hub"]
```

## State: `tui/conversation_store.py` and `reactive.py`

`reactive.py` provides two primitives: `Signal`, a mutable cell that notifies
subscribers, and `Computed`, a derived read-only value. A subscriber that raises
does not stop the others.

`tui/conversation_store.py` holds the TUI's `AppState` and `ConversationStore`:
input, overlays, the rendered conversation, metrics, the mode display,
approvals and workflow progress, all as signals. It lives for the application's
lifetime. It is not the kernel's `AppState` and not the provider's
conversation.

## Rendering: `tui/workspace/`

Two writers reach the terminal, and only two:

| Writer | Module | Writes |
|---|---|---|
| `Workspace` | `workspace/workspace.py` | The Live region at the bottom: status line, composer, overlays. Started once at startup and stopped once at shutdown, never per turn. |
| `ScrollBufferAppender` | `workspace/appender.py` | The transcript above it. The only component allowed to call `console.print()`. Each conversation event is rendered exactly once; the finished blocks of an answer still being written (`ConversationStore.on_stream_commit`, UXR-03) are printed once too, and the `text` event that ends it prints the rest. |

There is no background refresh thread. Signals request frames from a
`FrameScheduler`, which draws at most one frame per interval on the event loop.

The transcript is a narrative, not a log: one quiet row per tool call, the real
command and its result in plain words, failures expanded. Events carry data;
every colour and glyph comes from `tui/theme.py` at render time, so a theme
change restyles replayed history.

Other parts of `workspace/`:

| Area | Modules |
|---|---|
| Live components | `components.py` (status line, composer) |
| Decisions | `dialog.py` (the one frame every decision overlay draws), `overlays/` (approval, questions, terminals, subagents, registry lists), `picker.py` |
| Agents hub | `agents_hub/` (running work, attention, history, the library) |

## Input: `tui/input/`

`UnifiedInputSession` holds one raw-mode context for the application's lifetime.
It has two modes, each a declared list of capabilities:

- `IDLE`: the full set (triggers, history, cursor movement, mode cycling).
- `STREAMING`: reduced (queue a message, interrupt the agent, paste, edit).

A capability is a single-responsibility key handler. The dispatcher tries them
in order until one consumes the key. Adding a trigger character means
registering it in the `TriggerManager`; the dispatcher does not change.

`tui/triggers/` implements `/` (commands and skills) and `@` (file, directory
and subagent mentions). `tui/keymap.py` is the one registry of named key actions
per screen; `tui/actions.py` holds the defaults.

## Terminal: `tui/terminal/` and `tui/cbreak_reader.py`

`get_backend()` is the only place the platform is chosen. POSIX calls stay in
`posix_backend.py`; Windows console calls stay in `windows_backend.py`. `Key`
is canonical in `tui/cbreak_reader.py`.

## Runtime services: `tui/runtime/`

| Module | Role |
|---|---|
| `commands.py` | The command bus and command types (`SendMessageCommand`, `InterruptAgentCommand`, …) |
| `mode_manager.py` | The canonical runtime modes, for interactive and headless sessions |
| `session_log.py` | Session index and the conversation event log |
| `session_export.py` | Portable, redacted session exports |

These are used by headless runs too, which is why `mode_manager` and
`session_log` are not TUI-only despite their location.

## Transcript view: `tui/transcript/`

A fullscreen, scrollable view over an append-only log: an offset index, search,
selection and expansion (`log.py`, `view.py`, `fullscreen.py`, `sources.py`).

## The bridge

The TUI never reads the kernel directly. `TUISession` subscribes to kernel
events and writes the corresponding conversation events and signals. When a
feature crosses that boundary, the bridge is where it is documented and tested.

## Links

- `tui` imports `background`, `commands`, `mentions`, `agents`, `subagents`,
  `reactive`, `runners`, `memory`, `sessions`, `worktrees`, `tools` and
  `schedules` at module level.
- Imported by `runners` and `background` at module level, and lazily by most
  packages that need to show something.
- Guides: `docs/guides/tui.md`, `docs/tui-architecture.md`.
