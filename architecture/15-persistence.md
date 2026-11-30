# 15 — Persistence

Everything durable lives under `~/.agenthicc/` (the user) or `.agenthicc/` (the
project). This file maps each store to its owner and to what reads it back.
`docs/reference/storage.md` is the complete reference, with formats and
recovery rules; this is the map.

## One principle, used everywhere

A durable store is an append-only log or a transactional database, and whatever
is fast to query is derived from it and can be rebuilt.

| Truth | Derived from it |
|---|---|
| Kernel event log | Kernel `AppState` (fold), snapshots |
| Conversation journal | Provider memory (fold), subagent notices, usage |
| Conversation event log | The rendered transcript on resume |
| Background `events.jsonl` | The background SQLite index |
| Session directories | The session index |

## Per session: `~/.agenthicc/sessions/`

| Path | Owner | Read back by |
|---|---|---|
| `<id>.jsonl` | Kernel `EventProcessor` | Restore of kernel state |
| `<id>/metadata.json` | `tui/runtime/session_log.py` | Session discovery |
| `<id>/conversation.jsonl` | `SessionEventLog` | Transcript replay and metrics |
| `<id>/conversation-journal.jsonl` | `ConversationJournal`, `UsageLedger` | Provider memory, notices, usage accounting |
| `<id>/.owner`, `.owner.lock` | `SessionOwnerLease` | One live owner per session |
| `<id>/loop.json`, `loop.lock` | `runners/loop_scheduler.py` | `/loop` after a resume |
| `<id>/workflows/<run>/checkpoint.json` | `WorkflowCheckpointStore` | Workflow resume |
| `<id>/workflows/<run>/return.json` | `WorkflowCheckpointStore` | Delivering a child's result to the same parent turn after a restart |
| `<id>/workflows/<run>/.claim` | `WorkflowCheckpointStore` | Preventing a duplicate resume |
| `index.json`, `index.lock` | `SessionOpenCoordinator` | `--continue` and the session list |

## Per user

| Path | Owner | Contents |
|---|---|---|
| `~/.agenthicc/agenthicc.toml` | `config.py` | User configuration |
| `~/.agenthicc/trust.json` | `plugins/trust.py` | Extension trust records |
| `~/.agenthicc/tokens.json` | `auth.py` | Owner-only token file beside the keyring |
| `~/.agenthicc/providers/chatgpt/` | `providers/chatgpt/store.py` | ChatGPT plan sign-in: `host.json`, `accounts/<client_id>.json` (`0600`, atomic) and `.lock`, `active` (PRD-268) |
| `~/.agenthicc/state.json`, `state/` | `user_state.py`, the agents hub, command usage, agent defaults | Small per-user preferences |
| `~/.agenthicc/keybindings.toml` | `tui/keymap.py` | Key bindings |
| `~/.agenthicc/global.db` | `GlobalMemoryLayer` | Global memory tier |
| `~/.agenthicc/logs/` | `tui/diagnostics.py` | Diagnostic logs |
| `~/.agenthicc/background/` | `background/store.py`, `supervisor.py`, `inbox.py`, `notifications.py` | `events.jsonl`, the derived `index.sqlite3`, the operator inbox, the notification outbox, queue scheduler state, worker launch requests |
| `~/.agenthicc/session-service/` | `session_service/store.py` | Client-neutral session events and their index |
| `~/.agenthicc/schedules/` | `schedules/store.py`, `schedules/scheduler.py` | `schedules.sqlite3`, the service lease, the dispatch lock |
| `~/.agenthicc/runs/` | `runs/store.py` | Goal runs |
| `~/.agenthicc/orchestrations/` | `worktrees/store.py` | Parallel-worker manifests |
| `~/.agenthicc/worktrees/<repo>/` | `worktrees/manager.py` | The worker worktrees themselves |
| `~/.agenthicc/environment-trust.json`, `worktree-caches/` | `worktrees/environment.py` | Worktree-environment trust and declared caches |
| `~/.agenthicc/{tools,skills,agents,workflows,modes,commands,cli,themes}/` | The loaders in [13](13-extension-points.md) | User extensions |

## Per project: `.agenthicc/`

| Path | Owner | Contents |
|---|---|---|
| `.agenthicc/agenthicc.toml` | `config.py` | Project configuration |
| `.agenthicc/{tools,skills,agents,workflows,modes,commands,cli,themes}/` | The loaders | Project extensions |
| `.agenthicc/authored.json` | `plugins/authored.py` | A mirror of authored-extension provenance |
| `.agenthicc/worktrees/` | `subagents/pool.py` | Per-worker worktrees of a subagent pool |
| `.agenthicc/.staging/<run>/` | `subagents/pool.py` | A worker's staging area |
| Project memory database | `ProjectMemoryLayer` | Project memory tier |

## Locks and leases

Three patterns, chosen by how long the exclusion lasts:

| Pattern | Used for | Held |
|---|---|---|
| OS advisory lock (`InterProcessLock` in `runners/process_lease.py`) | A short read-modify-write: an index, a store append | Milliseconds; never across a turn |
| Owner lease file (`session_lease.py`) | One live process per session | The session's lifetime; recovered only when the owner's death is proven |
| Claim file (`WorkflowCheckpointStore`) | One process resuming a workflow run | The run |

A stale lease is replaced only when the recorded process is provably dead. A
process id read from disk is never signalled
([11](11-background-sessions-and-terminals.md)).

## What is not durable

- The TUI's reactive `AppState`: rebuilt from logs.
- The session memory tier: an in-process cache.
- A terminal's live process handle: after a restart the record is marked
  `orphaned` and the process is not reattached.
- A subagent worker's memory: only its result and transcript are kept.
