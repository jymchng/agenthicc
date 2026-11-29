# 09 — Memory and conversation

"Memory" means two different things in agenthicc. Keep them apart.

| | Conversation memory | Tiered memory |
|---|---|---|
| What | The message list a provider is sent | Facts and artifacts an agent stores and recalls |
| Modules | `memory/journal.py`, `memory/journaled.py`, `memory/compactor.py`, `memory/tool_history.py`, `runners/session_conversation.py` | `memory/layers.py`, `memory/router.py`, `memory/vector.py` |
| Durable form | An append-only, fsynced journal per session | SQLite per project and per user |

## Conversation memory

```mermaid
flowchart LR
    T["AgentTurnRunner"] -->|append / reset| JM["JournaledShortTermMemory"]
    JM -->|every transition, before the next model call| J["ConversationJournal (JSONL)"]
    J -->|fold on start| JM
    JM --> P["provider request"]
    C["Compactor"] -->|compare-before-commit reset| JM
    TH["tool_history"] -->|repair an interrupted tool tail| JM
    J --> NS["JournalNoticeSource"]
    J --> UL["UsageLedger"]
```

- **The journal is the truth.** `ConversationJournal` records every
  conversation-memory transition: message appends, full-state resets (retry
  rollbacks and compaction), turn markers and durable tool results. One JSON
  object per line, each with a sequence number.
- **Memory is a projection.** `JournaledShortTermMemory` is lauren-ai's
  `ShortTermMemory` with every append and reset mirrored to the journal.
  Folding the journal rebuilds the message list, so a crash mid-turn does not
  lose the turn.
- **Trimming is not journaled.** `trim_to_fit` changes only the in-RAM
  projection; the full history stays durable.
- **Ownership.** `SessionConversation` owns the provider-ready conversation for
  the whole session: across direct turns, mode changes, workflow switches,
  pauses and restarts. A turn acquires it for its duration. It is separate from
  the TUI's `ConversationStore`, which is only a rendering projection.
- **Lazy materialisation.** Folding the journal needs lauren-ai and a full read,
  so it happens on first use or on a worker thread, not before the first frame.

The journal is also where the subagent subsystem keeps its durable facts: pool
lifecycle, worker results and delivery records. That is why
`JournalNoticeSource` reads it.

### Compaction

`memory/compactor.py` serves both the proactive turn-boundary compaction and
the user's `/compact`. Both use the same journal-safe replacement. The
threshold policy lives in `AgentTurnRunner`; the compactor builds summaries and
protocol-preserving candidates. A candidate is committed only if the live
conversation has not changed while it was being summarised.

### Interrupted tool exchanges

A turn killed between a tool call and its result leaves an invalid tail.
`memory/tool_history.py` repairs it deterministically at the next turn, and the
repair is journaled.

## Tiered memory

| Tier | Class | Backing | Lifetime |
|---|---|---|---|
| Session | `SessionMemoryLayer` | In-process LRU with per-entry TTL | The process |
| Project | `ProjectMemoryLayer` | SQLite: namespaced key-value plus a content-addressed artifact table | The project directory |
| Global | `GlobalMemoryLayer` | The same pattern at `~/.agenthicc/global.db` | The user |

`MemoryRouter` is the single dispatch point: tier resolution, permission checks
and artifact publication. Agents never touch a layer directly.

`SemanticIndex` (`memory/vector.py`) is similarity search over session and
project memory. It is imported lazily because its vector store would otherwise
load the whole agent runtime before the first frame.

## Links

- `memory` imports only `supervised_tasks` at module level; `runners`, the TUI,
  `config` and `subagents` lazily.
- Imported by `runners`, the TUI and `subagents` at module level.
- Guide: `docs/guides/memory.md`. Storage: [15-persistence.md](15-persistence.md).
