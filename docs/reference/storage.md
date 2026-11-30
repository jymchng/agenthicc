# Storage reference

agenthicc uses several stores. They are not interchangeable and do not all
have the same replay guarantees.

## Session files

The default root is `~/.agenthicc/sessions/`. Note the layout asymmetry: the
**kernel event log sits beside** the session directory as one file, while every
other per-session artifact lives **inside** it.

| Path | Owner | Contents | Recovery |
|---|---|---|---|
| `~/.agenthicc/sessions/<id>.jsonl` | kernel `EventProcessor` | Serialized domain events | `restore_from_log()` folds valid events |
| `~/.agenthicc/sessions/<id>/` | session runner | The per-session artifact directory | — |
| `~/.agenthicc/sessions/<id>/metadata.json` | `tui.runtime.session_log` | cwd, model, timestamps | Session discovery/index |
| `~/.agenthicc/sessions/index.json` | `SessionOpenCoordinator` | Session index used by discovery and `--continue` selection | Rebuilt from session directories |
| `~/.agenthicc/sessions/index.lock` | `SessionOpenCoordinator` | Short session-index read/modify/write critical section | OS advisory lock; never held for a turn or TUI lifetime |
| `<id>/conversation.jsonl` | `SessionEventLog` | Reactive conversation events | Replay renderer/metrics |
| `<id>/conversation-journal.jsonl` | `ConversationJournal` / `UsageLedger` | Messages, resets and transactional state-replacement receipts, logical-turn/provider-step receipts, bounded partial-fragment diagnostics, hashed tool records, idempotent tool-recovery receipts, subagent worker/pool results, typed parent/child/peer communication events, and versioned usage records | Rebuild memory, roll back incomplete compaction, preserve committed work after a mid-turn failure, restore usage, resume interrupted turns without replaying completed side effects, recover complete subagent results, and rehydrate pending communication |
| `<id>/loop.json` | `runners.loop_scheduler.LoopStore` | Versioned recurring prompt/command definition, cadence, lifecycle, counters, and bounded error state | Rehydrate an explicit `/loop` after `--resume`/`--continue`; missed intervals are coalesced and stopped/expired records remain terminal |
| `<id>/loop.lock` | `runners.loop_scheduler.LoopStore` | Short atomic loop-record write lock | OS advisory lock; never held while an agent turn or scheduler callback runs |
| `<id>/.owner` | `SessionOwnerLease` | One live process owner for the whole durable session | Atomic claim/release; stale recovery only when process death is proven |
| `<id>/.owner.lock` | `SessionOwnerLease` | Short per-session critical section for owner publication, stale replacement, and release | OS advisory lock; never held for the session lifetime |
| `<id>/workflows/<run>/checkpoint.json` | `WorkflowCheckpointStore` | Versioned workflow context, frame identity, caller run ID, origin, semantic phase cursor, topology, journal cursor, and non-secret provider/profile/workspace identity | Rehydrate a paused or interrupted workflow and its callers |
| `<id>/workflows/<run>/return.json` | `WorkflowCheckpointStore` | Immutable bounded return packet, including artifacts and the parent frame and child run IDs | Recover the same parent turn after a restart |
| `<id>/workflows/<run>/recovery-error.json` | `WorkflowCheckpointStore` | Bounded, redacted diagnostic for setup, context, or checkpoint-storage failures that cannot produce a typed checkpoint | Display diagnosis after restart; never resumable by itself |
| `<id>/workflows/<run>/.claim` | `WorkflowCheckpointStore` | Atomic live-owner lease metadata (PID/host/owner/process-start identity only) | Prevent duplicate resume; reclaim only provably dead local claims |
| `~/.agenthicc/session-service/index.json` | `SessionEventStore` | Bounded redacted metadata projection: id, project root, lifecycle, timestamps, sequence, capabilities, and file fingerprint | Atomic rebuild from authoritative service JSONL files; never used as event truth |
| `~/.agenthicc/session-service/index.lock` | `SessionEventStore` | Short cross-process index merge lock | OS advisory lock; never held for session or turn lifetime |
| `~/.agenthicc/background/events.jsonl` | `BackgroundStore` | Authoritative append-only session lifecycle, queue admission, dispatch, and priority-audit events | Replay to rebuild background session state; queue-pending records survive restart |
| `~/.agenthicc/background/notifications/outbox.sqlite3` | `BackgroundNotificationOutbox` | Redacted notification payloads, configured destination snapshots, idempotency keys, delivery attempts, leases, and retry state | Reconcile event descriptors from `events.jsonl`; due deliveries resume after restart |
| `~/.agenthicc/background/operator-inbox.sqlite3` | `BackgroundInteractionInbox` | Exact pending approval/question/input metadata, CAS versions, idempotency receipts, and private accepted responses | Reconcile publication and stale/expired state against the owning background-session attempt; answers are omitted from public projections |
| `~/.agenthicc/background/index.sqlite3` | `BackgroundStore` | Derived SQLite index of the registry: one row per session with its full record, ordering/filter columns, an FTS5 trigram search index, and the applied log position | Caught up from the `events.jsonl` tail on read; rebuilt from the log when missing, corrupt, or out of step |
| `~/.agenthicc/background/queue-scheduler-v1.json` | `BackgroundSupervisor` | Last-dispatched project cursor for round-robin fairness | Advisory scheduler cursor; loss does not lose accepted queue records |
| `~/.agenthicc/background/queue-scheduler.lock` | `BackgroundSupervisor` | Cross-process admission/dispatch critical section | OS advisory lock; protects slot reservation and prevents duplicate effective dispatch |
| `~/.agenthicc/background/requests/<session-id>.json` | `BackgroundSupervisor` | Private worker launch envelope, including dispatch token and execution request | Replayed only when an accepted queued record is dispatched; request files are sensitive |
| `index.lock` | `SessionOpenCoordinator` | Short session-index read/modify/write critical section | OS advisory lock; never held for a turn or TUI lifetime |
| `~/.agenthicc/sessions/<id>/cassette/` | testing/recording services | LLM and approval fixtures | Deterministic replay |

!!! warning "`index.lock` appears twice and means two different locks"
    `~/.agenthicc/sessions/index.lock` guards the *saved-session* index used by
    the picker and `--continue`. `~/.agenthicc/session-service/index.lock`
    guards the *client-neutral* service index. They are separate files with
    separate owners and separate lifetimes. Every path in this page is written
    with its full root for that reason.

!!! warning "The kernel snapshot path is working-directory relative"
    `SystemSettings.snapshot_path` defaults to the literal
    `.agenthicc/snapshot.json` (`src/agenthicc/kernel/state.py:139`), a
    **cwd-relative** path, whereas the session runner passes an absolute
    `event_log_path` for the kernel log
    (`src/agenthicc/runners/tui_session.py:797-799`). A snapshot is therefore
    not scoped to the session directory the way the journal is. Do not assume
    `<id>/snapshot.json` exists.

The session runner currently places the kernel log beside the session directory
and the conversation stores inside the directory. Keep these names distinct in
support tooling.

## Repository schedules

| Path | Owner | Contents | Recovery |
|---|---|---|---|
| `~/.agenthicc/schedules/schedules.sqlite3` | `schedules.store.ScheduleStore` | Versioned definitions, immutable revision snapshots, audit entries, scheduler cursor, unique occurrences, run receipts, worktree/base-commit identity, and bounded outcomes | SQLite transactions and unique occurrence keys; service restart reconciles durable pending states against background sessions |
| `~/.agenthicc/schedules/scheduler.lock` | `schedules.scheduler.ScheduleServiceLease` | Exclusive ownership of the user's live schedule service | OS advisory lock; automatically released when the service exits or crashes |
| `~/.agenthicc/schedules/dispatch.lock` | `schedules.scheduler.ScheduleScheduler` | Cross-process critical section around pending-occurrence dispatch | OS advisory lock; a later owner retries the same durable occurrence/session identity |

The schedule database has owner-only directory/file permissions and uses WAL,
foreign keys, busy timeout, and full synchronous commits. Definition changes
create a new revision; occurrence receipts reference the definition revision
that created them. Deletion is a tombstone: future ticks stop while run
history, background sessions, and worktree artifacts remain available. See
[`guides/scheduled-workflows.md`](../guides/scheduled-workflows.md) for the
operator contract, recurrence semantics, and service lifecycle.

### Worker environment trust, caches, and provenance

| Path | Owner | Contents | Recovery |
|---|---|---|---|
| `~/.agenthicc/environment-trust.json` | `worktrees.environment.EnvironmentTrustStore` | User-local repository identity to exact manifest SHA-256 trust decisions; no environment values | A changed digest is untrusted until explicitly reviewed again |
| `~/.agenthicc/worktree-caches/{isolated,shared}/` | `WorktreeEnvironment` | Explicitly declared package/build caches; isolated entries are partitioned by repository, worktree, and cache name | Isolated entries are safe to discard; shared mutable entries use advisory locks |
| `~/.agenthicc/background/events.jsonl` worker records | `BackgroundStore` | Bounded successful setup and action receipts: manifest digest, command IDs, start/end, result, and exit code | Replayed with the worker record; command output and environment/secret values are not persisted |
| `~/.agenthicc/orchestrations/<id>.json` | `ManifestStore` | Bounded worktree-level setup receipts, including failed setup attempts that prevented a worker session from starting | Preserved with the orchestration for retry/diagnosis; no command output or environment values |

The project manifest itself is `.agenthicc/environment.toml` in the repository
and each worker checkout. Its SHA-256 is checked against the exact Git
repository trust decision before setup or an action runs. See
[`guides/worktree-environments.md`](../guides/worktree-environments.md) for
the schema, Bubblewrap prerequisite, and network/filesystem enforcement.

### Path provenance

Each location above is built by a real source expression, not inferred from
prose. Re-derive them with:

```bash
grep -rn 'Path.home() / ".agenthicc"' src/agenthicc --include=*.py
```

| Location | Built at |
|---|---|
| `~/.agenthicc/sessions/` | `src/agenthicc/runners/session_lease.py:51-54`, `src/agenthicc/memory/journal.py:55`, `src/agenthicc/sessions.py:18` |
| `~/.agenthicc/sessions/<id>.jsonl` | `src/agenthicc/runners/tui_session.py:797` |
| `~/.agenthicc/sessions/<id>/conversation.jsonl` | `src/agenthicc/tui/runtime/session_log.py:182` |
| `~/.agenthicc/sessions/<id>/loop.json` and `loop.lock` | `src/agenthicc/runners/loop_scheduler.py:251-256` |
| `~/.agenthicc/sessions/<id>/subagents/<pool-id>/` (`pool.json`, `<worker-id>.jsonl`) | `src/agenthicc/subagents/transcripts.py` (`TranscriptWriter`) |
| `~/.agenthicc/sessions/index.json`, `index.lock` | `src/agenthicc/runners/session_lease.py:492-493` |
| `~/.agenthicc/session-service/` | `src/agenthicc/session_service/store.py:56` |
| `~/.agenthicc/background/` | `src/agenthicc/background/store.py:25-26` |
| `~/.agenthicc/schedules/` and its scheduler/dispatch locks | `src/agenthicc/schedules/store.py` and `src/agenthicc/schedules/scheduler.py` |
| `~/.agenthicc/background/notifications/outbox.sqlite3` | `src/agenthicc/background/notifications.py` |
| `~/.agenthicc/background/operator-inbox.sqlite3` | `src/agenthicc/background/inbox.py` |
| `~/.agenthicc/background/input-inbox/<session-id>.jsonl` and `.lock` | `background.input_inbox.BackgroundInputInbox` | Owner-attempt-fenced live input, deferred stale-session recovery input, waiting/rearmed recovery reasons, and delivery receipts | Append-only, fsynced, deduplicated FIFO; deferred items are rebound to the next worker lease only after that worker claims the same session; recovery controls may be claimed by stable ID while ordinary messages remain queued in order; submitted text is sensitive and separate from lifecycle logs |
| `~/.agenthicc/background/terminals/` | `src/agenthicc/background/terminals.py:354` |
| `~/.agenthicc/state/agents-hub.json` | `src/agenthicc/tui/workspace/agents_hub/prefs.py:24-29` |
| `~/.agenthicc/cassettes` (default `--record-cassette`) | `src/agenthicc/cli/parser.py:61` |

## Session ownership and resume races

`<id>/.owner` is the authority for whether a process is attached to a durable
session. It contains only a versioned schema, session ID, opaque owner token,
PID, host, process-start token when available, acquisition time, and entrypoint;
it never contains prompts, transcript text, tool arguments, credentials, or
full command lines. The record is written to a private fsynced temporary file
and atomically published with restrictive permissions.

Every durable attach path acquires this lease before opening the session
service, restoring the kernel or conversation journal, touching `last_active`,
constructing providers/tools/workflows, or replaying the TUI transcript. This
includes `--continue`, `--resume SESSION_ID`, sessions-list Enter, headless
workflow execution, and background jobs that explicitly target a session.
Subagents, phases, tools, and workflow runners inherit the parent lease. The
workflow run's `<run-id>/.claim` remains a nested, separate guard for one
workflow's resumable state.

`--continue` selects and claims the newest matching session while holding the
short-lived `index.lock`. If that selected session is already owned, the
command reports `session_already_active` and does not fall back to an older
session or create a fresh one. The conflict includes only bounded PID, host,
entrypoint, and age diagnostics. The stable conflict exit status is `3`.

An owner left by a crash is reclaimable only when the local PID is absent, a
known zombie, or its process-start identity no longer matches. Unknown hosts,
malformed records, permission failures, unsupported identity checks, and
ambiguous OS errors fail closed. Release is idempotent and compares the opaque
owner token before removing `.owner`, so late cleanup cannot delete a newer
owner. A forced unlock is intentionally not provided.

Conversation-memory journals also contain bounded tool-exchange lifecycle
records. `tool_exchange_started`, `tool_exchange_result_recorded`,
`tool_exchange_committed`, and `tool_exchange_aborted` describe transaction
state without storing tool arguments or output in diagnostics; call IDs are
stored as short hashes. The canonical message append/reset records remain the
source used to rebuild memory. If a crash leaves an assistant tool batch with
missing results, `JournaledShortTermMemory` builds a detached candidate,
inserts deterministic interruption results only where Lauren-ai's validator
allows it, validates the complete result, and commits one atomic state
replacement. A known cancellation/queued-continuation race is repaired on the
same candidate by moving matching late results beside their assistant calls;
any uniquely identified missing call receives an explicit interruption error
result that says its outcome is unavailable—it never fabricates successful
tool output. This also covers a crash between persisting the assistant's tool
call and writing `tool_exchange_started`, and Lauren-ai's classification where
an unrelated later result makes an unanswered call appear non-adjacent; such a
result is never reassigned to the unanswered call. An unfinished exchange
record is corroborating evidence, not a prerequisite. Duplicate call IDs,
duplicate or orphan results, malformed messages, and any other ambiguous
shape remain blocked. The full candidate is validated before one atomic
commit. Failed validation or journal persistence leaves the original
projection unchanged.

If a persisted history cannot be repaired, opening the session does not discard
or hide its transcript, workflow checkpoint, or artifacts. The session exposes
a redacted readiness state (`repair_required`, `irrecoverable`, or
`journal_corrupt`) and blocks every provider request until full validation
passes. In the foreground, `/history repair` retries only deterministic local
repair; it never contacts a provider or removes history. Diagnostics expose
bounded issue codes and counts, never prompts, tool arguments/results, secrets,
or raw provider payloads. A checkpoint resume remains a separate explicit
operation and cannot silently restart at the workflow's first phase.

For repaired exchanges, the `tool_exchange_aborted` record includes a
versioned, stable `event_id` derived from the opaque exchange identity. The
same ID is carried by the `ToolExchangeRepaired` lifecycle signal and the
`tool_recovery` conversation projection. Multiple runner safety-net paths may
observe the repair, but journal replay and the TUI event store project that ID
only once. A journal receipt means the repair occurred; the reactive
conversation log records whether its user-facing notice was projected, so a
crash between those two writes does not hide the only diagnostic.

### Transactional conversation compaction

Automatic and manual compaction replace the live conversation through
`JournaledShortTermMemory.replace_state()` and
`ConversationJournal.replace_state()`. The journal writes three fsynced
records:

```text
state_replace_prepare(transaction_id, previous_messages, previous_summary)
reset(transaction_id, candidate_messages, candidate_summary)
state_replace_commit(transaction_id)
```

The prepare record is a rollback projection, not a provider message. Folding
applies the candidate only when its matching commit receipt exists. If a crash
or write failure leaves the transaction incomplete, `fold_path()` restores the
previous messages and summary; a later append first resolves any pending
replacement back to that prior state. A successful compaction therefore
rehydrates exactly the committed summary/recent-message projection, while a
failed one preserves the pre-compaction conversation. Legacy untagged `reset`
records retain their existing immediate semantics and require no journal
migration.

Because summary generation and exact token counting can yield while a turn
appends new messages, compaction compares its detached source snapshot with
live memory immediately before the replacement transaction. A mismatch skips
compaction and preserves the newer memory and journal projection. Manual
`/compact` also acquires the session-conversation ownership lease, preventing
it from racing an active agent turn.

`ConversationJournal._write()` records the prior file offset and truncates a
partial/failed append before propagating an I/O error. If rollback itself fails,
the operation remains a blocked durability failure: Agenthicc does not publish
the candidate in live memory or continue the affected detached turn. The
background session is marked recoverable with a bounded category such as
`compaction_persistence_failed` or `context_limit_unresolved`. Compaction
status records contain only the outcome, before/after estimates, summary
classification and bounded attempt count, fallback classification, recovery
reason, and exception class; they do not contain transcript text, provider
payloads, credentials, or headers. When summary generation is unavailable,
local fallback first removes whole old exchanges and may then excerpt only
recognized plain-text tool-result blocks. It preserves tool-call and result
identities and does not modify user-authored input or opaque provider-specific
blocks. The candidate is token-counted with system and tool schemas when
supported; an over-budget candidate is never committed. A failed candidate or
journal transaction leaves the pre-compaction projection recoverable.

### Provider-step recovery

The journal separates a user-facing logical turn from the provider requests
inside it. A streaming turn can append several valid assistant/tool exchanges
before a later network failure. The relevant records are:

```text
turn_started(T)
step_started(T, T:0, attempt-a)
step_committed(T, T:0, cursor=C0)
step_started(T, T:1, attempt-b)
step_interrupted(T, T:1, partial_chars=N)
partial_fragment(T, T:1, bounded text)
turn_failed(T, last_committed_step=T:0, cursor=C0)
```

`fold_path()` ignores receipts and partial fragments when rebuilding provider
messages. `fold_resume_state()` returns the latest committed step and the
interrupted step alongside the legacy `base_count`, allowing a resumed turn to
continue from the durable projection instead of rolling back to the start of
the user submission. The step runner may restore only the current attempt's
checkpoint. It must not restore a pre-turn snapshot after `step_committed`.

`turn_failed` is terminal bookkeeping for a provider/tool error and does not
reset or replace the folded messages. It carries `error_kind` (the exception type) and, when
known, `raised_at` (`package/module.py:LINE in function`: identifiers only, never exception
text); the key is optional, so a journal written without it folds as before.
`step_interrupted` has no `raised_at`, because lauren-ai's step signal names the exception
type only. `turn_aborted` remains the marker for an
explicit user cancellation. A partial stream is diagnostic evidence and is
never serialized as an ordinary assistant message, preventing malformed text
or incomplete tool JSON from being sent on a later request. All new metadata
is bounded and older journals containing only append/reset and legacy turn
markers remain readable. Workflow rehydration writes the non-terminal
`turn_recovery_started` marker while it is being handed off; only a completed
resume may write `turn_recovered`, so a crash during recovery cannot hide the
open turn. A direct-turn re-drive that fails again also writes
`turn_recovery_started` instead of terminal `turn_failed`, preserving the same
turn ID and tool records for the next `RunCoordinator` plan.

### Subagent result records

Subagent workers use isolated, ephemeral `ShortTermMemory` instances. Their
provider messages are not folded into the parent conversation. The durable
result boundary is instead recorded in the same
`conversation-journal.jsonl`:

- `subagent_worker_result` is written after each worker finishes and contains
  its complete final text, status, error, tool names, changed-path hints, and
  pool/task identity;
- `subagent_worker_notification_delivered` records, per worker attempt, that its
  finish notice reached provider memory; a notice is appended by stable message
  ID before this record is written, so a crash between the two redelivers
  nothing twice;
- `subagent_pool_result` is written only after every worker succeeds and
  contains the complete labelled aggregate plus its task fingerprint;
- `fold()` ignores both record kinds because they are not provider messages;
  `fold_subagent_worker_results()` and `fold_subagent_pool_results()` project
  them for diagnostics and complete-pool resume;
- each record is flushed and fsync'd before the worker/pool completion reaches
  the parent. This closes the interval in which a parent cancellation could
  otherwise lose output before lauren-ai committed the parent tool result.

A workflow pool's `subagent_pool_started` record includes its conversation,
run, frame, phase, and invocation under `phase_owner`. Workflow checkpoints
preserve `phase_invocation` across resume. A committed exchange associates each
terminal result with its invocation in `phase_pool_receipts`. The phase reads
these receipts to determine which pools it still needs to collect. The existing
stable notice IDs and delivery acknowledgements survive interruption and replay.

Every record kind declares its durability in
`agenthicc.memory.journal.RECORD_DURABILITY`. All kinds except `usage_record`
are durable: written and fsync'd before the append returns. `usage_record` is
advisory: a background writer thread appends and fsyncs it, and any queued
usage records are written before the next durable record, so sequence order
in the file is unchanged. Reads drain the queue first and `close()` flushes it,
so a clean shutdown loses nothing; a crash can lose only the last usage
records, which the ledger tolerates. Subagent and `agent_message_event` queries
come from an in-memory projection built by one pass over the file at first use
and extended by each append, so they no longer re-read a large journal.

Subagent communication uses the same journal without entering provider memory:

- `agent_message_event` records bounded sent, delivered, acknowledged,
  rejected, and question lifecycle transitions for one authenticated pool;
- A background pool records whether its worker updates can wake the owning
  direct session. Each delivered update uses its message ID in the provider
  journal so a resumed session can recover undelivered updates and skip ones
  already inserted.
- pending `ask_parent`/`ask_peer` requests can be rehydrated by
  `AgentMessageBroker.rehydrate(active_workers=...)`; workers not present in
  that live set receive an explicit `orphaned` outcome instead of leaving a
  continuation future hanging;
- replay is keyed by message/question ID, so duplicate journal lines do not
  deliver a message or wake a worker twice; and
- message payloads are coordination data only. Large artifacts remain in the
  authorized workspace and are referenced by validated artifact identity.

The full result is intentionally stored here. TUI scroll events and kernel
events expose only bounded previews, so a short `subagent_worker_done` line is
not evidence that the full worker output was discarded. Session exports and
journal files may contain user-provided prose, source code, paths, or secrets
returned by a worker and must be handled as sensitive artifacts.

## Client-neutral session projection

The service projection is stored separately at
`~/.agenthicc/session-service/<session-id>.jsonl` by default:

| Store | Owner | Contents | Recovery |
|---|---|---|---|
| `<id>.jsonl` | `session_service.SessionEventStore` | Versioned client-visible events, command acceptance records, and lifecycle metadata | Replay into `SessionSnapshot`; malformed lines are skipped |

This is a coordination/read-model ledger, not a replacement for the kernel
event log or conversation journal. Durable event sequences are per session.
`SessionService.compact()` explicitly removes records before a sequence and
clients requesting an older cursor receive `replay_gap` and must refresh their
snapshot. Ephemeral presentation events are never written to this store.

Service exports contain only the policy-filtered snapshot and durable event
projection. Project roots, workflow/agent fields, credentials, and private
payload keys are filtered before delivery; a support export can still contain
user prompts and tool results and must be reviewed before sharing.
The snapshot's `readiness` projection separately reports whether the session is
viewable, its provider history is validated, and a workflow checkpoint is
resumable. Readiness updates contain only bounded status values and booleans;
they never copy transcript or tool content into the service ledger.

Workflow checkpoints deliberately do not duplicate provider messages or
credentials. They store typed workflow state, the cursor into the session
journal, and only non-secret provider profile/workspace identity; the resumed
session resolves current environment secrets during startup. Writes use a
flushed temporary file followed by an atomic replacement, and checkpoint files
are kept under the session directory with restrictive permissions. Corrupt,
unreadable, stale, or plugin-mismatched checkpoints fail closed. Workflow
contexts have no framework-imposed serialized byte ceiling; they must still be
JSON-compatible, and available filesystem capacity is the practical limit.

Recovery identity follows the context schema rather than matching attribute
names by convention. `WorkflowCheckpoint.workflow_name` is the canonical run
owner. The default `WorkflowPlugin.checkpoint_context_owner_workflow_name()`
recognizes `WorkflowContext.workflow_name` as an owner identity and returns
`None` for other context types. A custom plugin can override the hook to
declare an owner identity in its decoded context. In particular,
`CreateWorkflowContext.workflow_name` is an authored-workflow slug, not the
`create_workflow` run owner; it round-trips unchanged and is not compared to
the checkpoint owner. A context `run_id`, when supplied, remains validated
against the checkpoint. Registry membership, plugin fingerprint, topology,
phase/index, conversation cursor, and single-owner claim checks remain
independent fail-closed guards.

### Workflow stack checkpoint links

Schema version 2 requires `frame_id`, `parent_run_id` (nullable), and
`origin`. For a checksum-verified schema-1 checkpoint without those fields,
the reader uses the existing run ID as the base frame, a null parent, and
`selection` as the origin. The normal resume validation and claim still
apply. Discovery leaves the saved file intact. The next checkpoint save at
a higher revision writes schema 2 atomically. The kernel event log
reconstructs the stack projection and delivered markers. The conversation
journal provides the durable start receipt for each keyed parent turn.

### Active workflow checkpoint topology

`WorkflowCheckpoint.phase_index` is an index into the active phase graph for
that run, not necessarily an index into the plugin registry's complete
`PhaseSpec` list. New checkpoints also store `topology_version`,
`topology_fingerprint`, `topology_profile`, and `topology_phase_names`. The
snapshot contains only ordered phase names and graph identity; it contains no
prompts, messages, artifact bodies, credentials, or provider tokens.

Fixed declarative workflows use the inherited
`WorkflowPlugin.resolve_checkpoint_topology()` implementation. A profiled or
dynamic workflow reconstructs the graph from persisted typed context through
that resolver. The handle derives the index before phase-entry, boundary, and
failure writes, so lifecycle journal records and TUI annotations use the same
coordinate. Recovery resolves the topology without provider calls and rejects
changed topology identity or a name/index mismatch. A pre-topology checkpoint
is migrated only when the resolver can determine its graph unambiguously; an
ambiguous record remains inspectable and is never silently reset to `INIT`.

### Phase-boundary lifecycle

Stateful workflows use `PhaseSpec` as the canonical graph and keep the live
cursor in their typed context. A runtime `PhaseAnnotation` is projected to the
TUI and `WorkflowRunHandle` before each phase turn; it contains the workflow,
phase/index/total, run identity, intent, effective model, iteration/attempt,
status, and optional plan version. It is not copied into the stable prompt
prefix or treated as durable progress by itself.

After a transition tool commits the next state and output, the runner writes a
completed-boundary checkpoint through `WorkflowRunHandle.save_checkpoint()` via
`checkpoint_phase_boundary()`. The checkpoint is written before the next
provider turn, including retries, rejection/repair loops, dynamic iterations,
and complete/exited/failed terminal outcomes. A phase-entry checkpoint and a
completed-boundary checkpoint are separate lifecycle events. A serialization
or storage failure raises `PhaseBoundaryError` and stops the runner; it cannot
be reported as a successful transition.

Resume reconciliation runs before any phase prompt or recovery question. It
validates the checkpoint and plugin/plan identity, verifies the workflow's
phase receipts, and consults durable journal state. The authority order is a
valid newest boundary checkpoint, verified contiguous receipts newer than a
stale cursor, durable workflow events, and finally transcript text only as
advisory context. The reconstruct-site receipt reader therefore advances a
stale `INIT` cursor to the earliest verified incomplete phase without replaying
`INIT`. Reconciliation is idempotent and does not duplicate conversation
messages, memory, receipts, or artifacts.

Checkpoint payloads contain typed state, phase history, artifact references,
retry/rejection data, and redacted cache diagnostics. They exclude the
`ConversationStore`, session memory, events/locks, browser/provider clients,
open files, callbacks, and credentials. Resume attaches the already-open
session memory and preserves its conversation ID; persistence never copies the
conversation and does not guarantee a provider cache hit.

`create_workflow` checkpoints require a repair budget with the original
cycle allowance and usage. The workflow records an exhausted budget as a
terminal failure. A checkpoint missing the budget cannot resume.

The session's existing `ConversationJournal` also records a redacted
`workflow_phase_boundary` index after a completed checkpoint is durable.
`fold_workflow_phase_boundaries(run_id, workflow_name)` exposes only validated
phase names and cursor metadata for recovery. It is auxiliary evidence: a
missing or failed journal append never invalidates a successful checkpoint, and
it contains no prompt text, tool arguments, artifact bodies, or secrets.

### `reconstruct_site` evidence package

The reconstruct workflow keeps large, typed research and validation bodies in a
workspace-scoped evidence package rather than duplicating them in the session
checkpoint:

```text
.agenthicc/reconstruct_site/<run-id>/
  manifest.json
  phases/<phase>/<attempt>/<kind>-<content-hash>.<suffix>
```

`manifest.json` is schema-versioned, revisioned, mode-600 where supported, and
published with the same atomic replacement primitive as workflow checkpoints.
Each complete artifact records a content hash, byte count, media type, phase,
attempt, source, workspace-relative path, and source-cell provenance. Repeated writes with the same
run/phase/attempt/kind/content hash return the existing record. Stale records
remain visible after a validation re-entry so the user can audit what changed;
they are not accepted as current evidence.

The checkpoint carries only the manifest path/revision, required and stale
artifact IDs, screenshot IDs, profile/plan version, and a compact digest. The
body is rehydrated from disk on resume and verified against its hash and byte
count first. A missing file, malformed manifest, path escape, symlink escape,
or content mismatch is a typed recoverable error, not an implicit restart or a
successful phase. There is no framework-imposed one-megabyte checkpoint
ceiling; large bodies are externalized and normal JSON, filesystem, and
configured operational limits still apply.

Browser screenshots remain owned by the existing browser artifact store. The
reconstruct manifest links a validated workspace-relative browser path and
records the capture identity (route, sanitized URL, source revision, viewport,
dimensions, device scale, page state, role, backend, artifact ID, hash, and
status), plus nullable font/image/network load results and redaction status.
The browser artifact ID is a file reference, not part of the capture identity,
so a repeated unchanged capture is deduplicated even when the browser adapter
allocates a new ID. It never stores cookies, authorization headers, URL
credentials, or fabricated image bytes. Missing Playwright/CloakBrowser is
recorded as `degraded` evidence with the reason and no artifact ID.

PRD-178 adds typed research artifacts for the route/surface inventory,
viewport environment matrix, visual measurements, interaction traces,
responsive observations, and `fidelity_baseline`. A baseline links each
required observation cell to its receipts and artifacts. The checkpoint stores
only its baseline ID, manifest revision, and compact coverage counts/blocking
cell IDs; resume verifies the manifest before rehydrating the full coverage
matrix. `pending`, `unavailable`, `waived`, `not_applicable`, `stale`, and
`contradictory` are distinct statuses; `not_applicable` is only valid with a
recorded reason. Only complete cells, explicit exclusions, or user-approved
unavailable exceptions can pass the research gate. A PRD-177 checkpoint
retains its persisted `reconstruct-site.v2` graph on resume, so PRD-178
research phases are not silently inserted into an existing run.

The package also records profile-skipped phases and re-entry history. These
records make a final evidence package explain both what was verified and what
was intentionally outside the selected scope.

Active
`running`, `pausing`, and `resuming` records are classified as interrupted on
startup and are never executed automatically. `/workflow resume` claims one
record atomically and rehydrates it into the existing `SessionConversation`.
Error finalization releases the claim after durable persistence. A deliberate
same-process Esc pause may retain its owner claim for the existing fast resume
path; terminal completion, failure, reset, and clean shutdown release it.

Workflow error checkpoints retain structured `pause_reason`, `failure_kind`,
bounded sanitized failure text, the last safe phase boundary, and an error
revision. A valid typed context is stored with `status="paused"`, making every
ordinary provider, tool, phase, timeout, validation, cancellation, or unknown
workflow exception recoverable without restarting phase one. The exception
category is diagnostic only. During startup, a bootstrap checkpoint with
`context_ready=false` is intentionally diagnostic-only. If context encoding or
the primary checkpoint write fails, `recovery-error.json` records the safe run
identity and error category atomically. Its record revision cannot move
backward. It contains an intent digest rather than raw user intent, is capped
and mode 600, and is removed by an explicit workflow reset; it is never used
to fabricate a context for resume.

For a transient provider response such as HTTP 429, the durable sequence is:

```text
provider step in phase P
  -> typed context cursor is synchronized to P
  -> paused checkpoint(session_id, run_id, P, revision=N+1)
  -> run claim released
  -> exact run selected after restart
  -> latest checkpoint rehydrated
  -> runner.resume(context) at P
```

`INIT` is therefore a valid recovery cursor only when it was the phase active
at the failure. A session ID identifies the shared conversation, while the
workflow `run_id` identifies the phase graph and typed state; restoring one
without the other is incomplete. The TUI and headless entry points use the
same recovery coordinator and reject ambiguous or unsafe records rather than
falling through to a fresh run.

Checkpoint writes are monotonic. Replaying the same finalizer with an
identical revision and payload is idempotent; a different payload at the same
revision is rejected as a conflict, preventing a late cleanup callback from
overwriting the saved phase with stale `INIT` state.

Workflow claims are published differently from ordinary checkpoints: the
complete, fsynced JSON metadata is installed atomically, so a process killed
while acquiring a claim cannot leave an empty or partially written `.claim`
that blocks recovery forever. On platforms exposing `/proc`, the claim also
stores the owner's process-start identity. A reused PID is therefore treated
as the old owner being gone, and a zombie process is reclaimable because it
cannot execute a workflow. A genuinely live owner remains protected; the
`run_already_claimed` diagnostic includes bounded owner/PID/host metadata and
instructs the user to close or resume the run in the other agenthicc process.
Legacy claims without a process-start identity retain fail-closed PID
behaviour.

### `goal_flow` dynamic goal records

`goal_flow` stores its ordered goal list in the normal typed workflow
checkpoint. The `goal_list_version: 3` section is the canonical representation
for new runs:

| Field | Meaning |
|---|---|
| `goal_records` | Ordered records with stable `goal_id`, text, status, attempts, implementation summary, verification evidence, and affected files |
| `active_goal_id` | The current non-verified goal; `goal_index` is only a derived compatibility projection |
| `goal_list_revision` | Starts at `0` after initial planning and increases once per accepted append/insert |
| `goal_mutation_receipts` | A bounded audit window containing revision, operation, committed index, phase, active ID, disposition, and bounded reason |

`GoalStatus` is `pending`, `active`, `postponed`, `verified`, `skipped`, or
`deleted`. `verified`, `skipped`, and `deleted` are terminal dispositions;
`skipped` and `deleted` are never presented as verified work. The checkpoint
writer persists a new record and receipt through
`WorkflowRunHandle.save_checkpoint` before any `append_goal`, `insert_goal`,
or phase-plan control reports success. The owner lock serializes calls in one
runner; the checkpoint store's monotonic revision and atomic replacement
prevent a stale writer from replacing a newer checkpoint. A failed validation
or write restores the pre-mutation context and does not publish a success
event.

During `IMPLEMENT_GOAL` and `VERIFY_GOAL`, the agent also receives exactly
these stable-ID controls:

```python
postpone_phase(phase_id: str, reason: str)
skip_phase(phase_id: str, reason: str)
bring_forward_phase(phase_id: str, reason: str)
delete_phase(phase_id: str, reason: str)
```

The ordered goal table includes each opaque `phase_id`. Pending and postponed
records can be changed immediately; a control targeting the active record is
first checkpointed as `phase_control_requested`, then finalized at the safe
boundary after the current agent turn. If the process stops between those two
checkpoints, resume sees the request on the active `GoalRecord` and finalizes
it exactly once. `bring_forward_phase` moves a pending/postponed record to the
front of eligible work without interrupting the active record. Postponed work
is promoted in deterministic list order only after ordinary pending work is
exhausted. Deleted records remain as logical tombstones so evidence and audit
history are never erased.

The conversation journal carries bounded `phase_control_requested`,
`phase_plan_mutated`, and `phase_control_rejected` events. The scroll appender
renders each request, commit, or rejection as one compact notice; it does not
print the full plan or unbounded prompt content.

`goal_list_mutated` follows the same projection rule. The runner writes the
checkpoint first and then appends the bounded event containing the operation,
zero-based index, list count, revision, and active-goal metadata. The TUI
converts the index to a human-facing one-based position and renders one
presentation notice; it never uses the notice to decide whether the mutation
was committed. Event-ID deduplication and replay preserve exactly-once visible
presentation without changing the durable goal list.

The records remain compact workflow metadata: provider conversation messages,
memory objects, live tool handles, and artifact bodies are not copied into
this section. Receipt retention is capped at 128 records
(`src/agenthicc/workflows/goal_flow/runner.py:63`). Phase-control reasons are
bounded by `GoalFlowParams.max_phase_control_reason_chars` (default 2048),
and receipts can be bounded with `max_phase_mutation_receipts` (default 128).
Goal text is bounded
by `GoalFlowParams.max_goal_text_chars` (default 4096), and the list is bounded
by `GoalFlowParams.max_goals` (default 1000); invalid values are rejected
rather than silently truncated or clamped.

Older checkpoints with only `goals`, parallel evidence/file arrays, and
`completed_goal_indices` are migrated when decoded. IDs are deterministic
`legacy-<original-index>-<text-hash>` values, completed indices become
`verified`, and the saved active cursor becomes `active`. A dynamic checkpoint
missing its active ID, containing duplicate IDs, invalid statuses, negative
revisions, malformed receipts, or an active verified record is rejected with a
recovery diagnostic. It is never treated as permission to start a new
clarification/INIT run.

## Project and global stores

| Store | Default location | Data |
|---|---|---|
| Project memory | `.agenthicc/memory/project.db` | Namespaced KV and artifacts |
| Workspace file cache | `.agenthicc/cache/file-cache.db` | Freshness-validated file contents |
| Extension trust | `~/.agenthicc/trust.json` | Resolved path → SHA-256 records for trusted project extensions (`agenthicc trust`); owner-only, written atomically, never stored in a repository |
| Authored staging | `.agenthicc/.staging/<run-id>/` | Candidate files kept out of discovery until publication |
| Authored provenance | `.agenthicc/authored.json` | The project's view of installed artifacts and their validated digests |
| Authored versions | `.agenthicc/authored/versions/<name>/<digest>/` | Up to five previous approved versions per artifact |
| Authored authorization | `~/.agenthicc/authored/<workspace-digest>/` | Operator-owned approval tickets, version identities, and pending-install recovery snapshots |
| Global memory | `~/.agenthicc/global.db` | User-wide KV values |
| ChatGPT plan sign-in | `~/.agenthicc/providers/chatgpt/` | `host.json` (one host id per installation), `accounts/<client_id>.json` (credential record: tokens, identity, background-use answer; `0600`, replaced atomically), `accounts/<client_id>.lock` (refresh lock) and `active`; directories `0700`, never under a workspace root, no keyring (PRD-268) |

These locations are fixed; no setting relocates them. An unreadable trust
store trusts nothing rather than being overwritten.

## Durability rules

- Kernel and conversation journal writes are append-oriented JSONL.
- The journal fsyncs transitions so an interrupted turn can be detected.
- A corrupt trailing JSONL line may be the signature of a crash during a write;
  readers currently tolerate it according to their fold policy.
- SQLite layers survive process restarts but need schema/version migration
  planning before format changes.
- Session memory and in-process semantic fallback are not durable by themselves.
- Cassettes can contain prompts, outputs, paths, and approval data; treat them
  as sensitive test artifacts.

## Retention and bounds

Every bound below is a literal default read from source, not a policy
aspiration. Change a value by editing the cited default (or the corresponding
config key); nothing else in this table is enforced by convention.

| Bound | Default | Defined at |
|---|---|---|
| `goal_flow` mutation receipts kept in context | `128` records | `src/agenthicc/workflows/goal_flow/runner.py:63` (`_MAX_MUTATION_RECEIPTS`) |
| `goal_flow` goals per run | `1000` (configurable up to `10000`) | `src/agenthicc/workflows/goal_flow/runner.py:57-58` |
| `goal_flow` goal text | `4096` chars (configurable up to `65536`) | `src/agenthicc/workflows/goal_flow/runner.py:56,59` |
| Kernel snapshot cadence | every `100` events | `src/agenthicc/kernel/state.py:137` (`snapshot_every_n_events`) |
| Background activity payload | `64_000` bytes | `src/agenthicc/background/settings.py:30` (`max_activity_bytes`) |
| Background trash retention | `30` days | `src/agenthicc/background/settings.py:31` (`trash_retention_days`) |
| Concurrent background workers | `2` (`2` per project) | `src/agenthicc/background/settings.py:24-25` |
| Background staleness threshold | `30.0` s | `src/agenthicc/background/settings.py:27` (`stale_after_s`) |
| Loop default interval | `600` s (`10` min) | `src/agenthicc/config.py:1394` (`default_interval_s`) |
| Loop lifetime | `259200` s (`72` hours) | `src/agenthicc/config.py:1397` (`max_age_s`) |
| Loop payload | `16384` UTF-8 bytes | `src/agenthicc/config.py:1398` (`max_prompt_bytes`) |
| Loop consecutive failures | `3` | `src/agenthicc/config.py:1399` (`max_consecutive_failures`) |
| Concurrent background terminals | `4` (`8` per project) | `src/agenthicc/background/settings.py:33-34` |
| Terminal stored output | `64_000` bytes (floor `1024`) | `src/agenthicc/background/settings.py:35`; `src/agenthicc/background/terminals.py:74,531` |
| Terminal record retention | `30` days | `src/agenthicc/background/settings.py:38`; pruned via `src/agenthicc/background/terminals.py:421` |
| Background session idle wait for a terminal or subagent pool | `3600` s (`1` to `604800`) | `src/agenthicc/background/settings.py` (`DEFAULT_IDLE_HOLD_MAX_S`, `idle_hold_max_s`) |
| Wake turns for finished terminals and pools per background session | `50` (`1` to `10000`) | `src/agenthicc/background/settings.py` (`DEFAULT_IDLE_HOLD_MAX_WAKES`, `idle_hold_max_wakes`) |

Two bounds deserve a caveat:

- The terminal and background values are **configurable**, so a deployment may
  differ. `src/agenthicc/background/terminals.py:531` clamps output to `max(1024, configured)`, and
  `src/agenthicc/background/terminals.py:535` clamps retention with `max(0, configured)` — a retention of
  `0` means "do not prune".
- Workflow contexts have **no** framework-imposed serialized byte ceiling
  (see below); filesystem capacity is the practical limit.

Confirm the current values in your checkout with:

```bash
grep -n 'max_activity_bytes\|trash_retention_days\|terminal_max_output_bytes\|terminal_retention_days' \
  src/agenthicc/background/settings.py
```

Completed provider calls are stored as `kind: "usage_record"` entries with
`schema_version: 1`. The message fold ignores these entries; the usage fold
keeps the latest valid record for each local `record_id` and tolerates a
corrupt trailing line. Usage records contain token/cost metadata only, never
prompts, completions, tool arguments, or credentials. Legacy `tokens` events in
`conversation.jsonl` remain a read-only compatibility fallback.

## Safe cleanup

Use the CLI to inspect sessions before removing files:

```bash
uv run agenthicc sessions list
uv run agenthicc sessions show SESSION_ID
uv run agenthicc sessions inspect SESSION_ID
uv run agenthicc sessions export SESSION_ID --output session-export.json
```

`sessions inspect` reads the durable artifacts without printing conversation or
tool payloads. It reports available files, valid and corrupt record counts,
conversation/tool/token totals, workflow completion, and whether the journal
contains an incomplete turn that can be resumed. Add `--json` for automation.

`sessions export` writes one versioned JSON document containing the kernel
events, session metadata, conversation events, durable conversation journal,
and any cassette records for the selected session. Credential-shaped fields
and common API-key, bearer-token, and provider-token strings are replaced with
`<redacted>`. Corrupt JSONL lines are omitted and counted in the export
manifest, so a crash-damaged trailing record does not prevent support export.
The destination is written atomically and existing destination files are
replaced.

Exports are portable support artifacts, but inspect them before sharing: user
prompts, tool results, file paths, and model output can still contain sensitive
project information that cannot be identified reliably by generic redaction.

Never delete the entire home or workspace directory to clear a session. Remove
one identified session directory or use a future retention command once the
storage lifecycle work is implemented.

## Background-session registry

Background execution adds a local registry at `~/.agenthicc/background/`
(`src/agenthicc/background/store.py:25-26`):

| Path | Owner | Contents | Recovery |
|---|---|---|---|
| `events.jsonl` | `background.BackgroundStore` | Authoritative ordered create/update/delete lifecycle events; `created` carries the full record, `updated` only the changed fields plus `last_active` | Rebuilds the derived index when it is missing or incompatible; same-inode appends apply only the complete tail |
| `index.sqlite3` (+ `-wal`, `-shm`) | `background.BackgroundStore` | Derived session index: full records, ordering/filter columns, FTS5 trigram search text, and the applied inode/offset/mtime/sequence | WAL mode, `synchronous=NORMAL`, mode 600; readers apply the complete tail; schema/inode mismatch, truncation, same-size rewrite, sequence gap, or corruption rebuilds it from `events.jsonl` |
| `registry.lock` | `BackgroundStore` | Cross-process advisory lock | Recreated automatically |
| `queue-scheduler-v1.json` | `BackgroundSupervisor` | Last-dispatched project cursor for round-robin fairness | Advisory state; accepted queue records remain in the event log |
| `queue-scheduler.lock` | `BackgroundSupervisor` | Cross-process queue admission/dispatch lock | Serializes slot reservations and prevents duplicate effective dispatch |
| `requests/<id>.json` | `BackgroundSupervisor` | Mode-600 worker launch request, including the dispatch token | Read by the owned worker; pending requests are recovered after restart |
| `notifications/outbox.sqlite3` | `BackgroundNotificationOutbox` | Durable webhook/local-notification outbox; stores endpoint URL and environment-variable name but never the resolved secret value | Re-enqueued idempotently from redacted lifecycle-event descriptors; WAL database in a mode-700 directory and mode-600 main file |
| `trash/<id>-<nonce>/` | `BackgroundStore` | Exact deleted artifacts plus `manifest.json` | `agenthicc agents restore <id>` |

The background registry is a rebuildable index, not a second conversation or
workflow journal. `index.sqlite3` (AGX-03) is derived: `events.jsonl` remains
authoritative. The index records how far into the log it has applied — inode,
byte offset, modification time and sequence — and a reader that finds the log
longer applies only the complete tail, inside one `BEGIN IMMEDIATE`
transaction that re-reads the position first, so two processes never apply the
same events twice. A writer applies its own append before releasing the
registry lock. Truncation, rotation, a same-size rewrite, a sequence gap, a
schema change or a corrupt file rebuilds the index from the log; the rebuild
reports its progress, the agents hub shows recent sessions read from the
end of the log until it finishes, and closing the hub cancels it (its
transaction rolls back). A registry written before the index still holds a
`projection-v1.json` snapshot: the first open imports it and replays only the
events after it, then deletes the file, because replaying a long log of
full-record update events can take minutes. Windows, counts, filters,
orderings and search are SQL queries, so a fresh process reads one window of
rows without folding the log. Schema version 4 (AGX-05) adds the columns and
indexes the agents hub filters and sorts by — project, agent (workflow or
worker role), goal run, labels, pin and creation time — so an older index is
rebuilt once from the log. Search splits the query into words; each word must
match, in any order, a case-insensitive substring of the session's ID, title,
intent, labels, latest activity, workspace and workflow; with SQLite's FTS5
`trigram` tokenizer the match uses an index, and without FTS5 the same `LIKE`
runs over a plain column. Session artifacts remain under
`~/.agenthicc/sessions/<id>/` and
are consumed by the existing session/kernel persistence code. Events are
written with append and fsync semantics; an incomplete trailing line is not
applied, and the next writer truncates only that partial tail before appending
a new sequence. A deletion tombstone prevents an old worker from resurrecting
a deleted session.

Since AGX-04 an `updated` event carries only the fields whose serialized value
changed, plus `last_active` — a heartbeat or a pin is about 170 bytes instead
of a 1.7 KB copy of the record. Replay applies `changes` with
`BackgroundSession.evolve`, which keeps every field the event does not name, so
logs that mix older full-record `updated` events with delta events replay
identically and need no migration. A changed `mode_name` is always written
together with its `mode_application_status`, because `evolve` treats a mode
name that arrives alone as a new, still-pending request. The provisional view
shown during an index rebuild can rebuild a session created before its log
window only from an older full-record `updated` event, not from a delta.

A hosted session publishes its local controller endpoint in
`~/.agenthicc/sessions/<id>/.controller` with private permissions. The file
contains the authentication material for the local endpoint. Detach records
the lease owner, controller generation, input sequence and handoff ID in
the background lifecycle log. The existing session-owner record remains the
writer authority. The background attempt and scheduler slot change at the
commit event. Reattach keeps that writer and releases the background slot.

The agents hub watches `events.jsonl`, `input-inbox/` and the open agent's
journal for changes instead of polling them, and creates `input-inbox/` if it
is missing so that watch starts armed.

The hub remembers its sort, grouping, pinned order and what you have seen of
each agent's activity in `~/.agenthicc/state/agents-hub.json`
(`AGENTHICC_AGENTS_HUB_STATE` overrides the path). The file is advisory: a
missing or unreadable file restores the defaults, and the seen marks are capped
at the 2,000 most recently changed agents.

Workers claim a lease before execution and heartbeat while active. A missing
worker or expired heartbeat is shown as `orphaned`; the default restart policy
does not relaunch it. Resume and retry are explicit operations. Background
deletion first cancels live work and moves only the resolved session directory
and its matching kernel journal into recoverable trash. It never recursively
targets the project root.

Detached goal workers add the following bounded fields to the background
session record; lifecycle fields are projected to the linked goal run where
applicable:

| Field | Meaning |
|---|---|
| `worker_pid` / `pid` | Canonical child-worker PID; retained after exit for correlation, never a kill authorization by itself |
| `worker_started_at` | Worker claim/launch timestamp |
| `worker_finished_at` | Finalization timestamp |
| `worker_exit_code` | Process outcome (`0`, non-zero failure, or `130` cancellation) |
| `worker_exit_reason` | `workflow_complete`, `recoverable_error`, `irrecoverable_error`, `idle_after_thinking`, `cancelled`, `cleanup_timeout`, or launch/recovery reason |
| `worker_finalization_attempts` | Idempotency counter for terminal finalization |
| `worker_cleanup_error` | Bounded optional resource-cleanup diagnostic |
| `mode_name` | Background-session field containing the canonical mode used to construct its runtime; empty for legacy or not-yet-initialized sessions |

The worker appends a `worker_exited` audit event after the terminal session
transition. A duplicate finalizer observes the existing attempt and does not
append another terminal event or overwrite a completed result. The detached
worker returns normally from its module entry point; it does not signal the
launcher, parent shell, attached TUI, or a PID obtained from stale metadata.
Attached goal runs do not use this finalizer.

### Background-terminal registry

Owned `run_bash`/`run_command` terminals use a separate child registry:

| Path | Owner | Contents | Recovery |
|---|---|---|---|
| `terminals/events.jsonl` | `background.TerminalStore` | Versioned terminal upserts, bounded output, lifecycle state | Folded by terminal ID |
| `terminals/registry.lock` | `TerminalStore` | Cross-process advisory lock | Recreated automatically |

Records link `terminal_id` to the originating `session_id`, `parent_job_id`,
and optional tool-call ID. Active records found without a live manager are
marked `orphaned`; they are never relaunched and their stored PID is not used
as an arbitrary process-discovery mechanism. Parent-session cancellation uses
only the persisted process group associated with that exact session to request
cleanup. Output and metadata obey the configured terminal byte/retention
limits and are redacted before persistence or JSON display.

PRD-151 terminal records also retain the declared `lifecycle`, readiness result
and evidence, deadline owner, termination reason, cancellation flag, and
cleanup result. A service remains an owned `running` record after readiness;
its readiness milestone is not stored as a finite-command `exited` result.
