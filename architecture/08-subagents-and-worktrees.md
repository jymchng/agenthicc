# 08 — Subagents and worktrees

Subagents exist to make work faster by running it in parallel. A subagent
behaves like the main agent: it gets the parent turn's delegable tools and is
judged by what the runtime observed it do, not by what it says.

## The pieces

| Module | Role |
|---|---|
| `subagents/tool.py` | Builds the session-bound `spawn_subagents` tool |
| `subagents/pool.py` | `SubagentPool` and `SubagentWorker`: fan-out, fan-in, aggregation |
| `subagents/types.py` | `SubagentTypeSpec` and the role registry |
| `subagents/policy.py` | Immutable policy snapshots for delegated execution |
| `subagents/communication.py` | `AgentMessageBroker` and the parent/worker tools |
| `subagents/directory.py` | Which workers may message which, across pools |
| `subagents/delivery.py` | Runtime-authored notices: finished workers, questions, updates, finished terminals |
| `subagents/phase.py` | Ownership of pools admitted by a workflow phase |
| `subagents/providers.py` | `ProviderRouter`: the operator-listed provider profiles a worker may run on |
| `subagents/dependencies.py` | Validation of a pool's task graph and the context a dependent receives |
| `subagents/isolation.py` | One git worktree per file-changing worker |
| `subagents/bootstrap.py` | Preparing each pool worktree: `.worktreeinclude` copies and trusted setup |
| `subagents/spawn_mode.py` | Foreground or background spawn, and the background receipt |
| `subagents/transcripts.py`, `subagents/events.py` | Per-worker transcripts and the event contract |
| `subagents/workflow_worker.py` | Running a delegated workflow in a worker's private conversation |
| `subagents/fork.py` | Recording the parent's last request and starting a fork from it (SUBAGENT-33) |

## A pool's life

```mermaid
sequenceDiagram
    participant P as Parent turn
    participant T as spawn_subagents
    participant PL as SubagentPool
    participant W as SubagentWorker (xN)
    participant J as Journal
    participant N as NoticeSource
    P->>T: tasks
    T->>PL: validated tasks + policy snapshot
    PL->>W: one worker per task (bounded concurrency)
    Note over W: fresh memory, own turn, own worktree if it changes files
    alt background
        T-->>P: receipt: not blocked, you will be resumed
        W->>J: worker result (durable)
        J->>N: undelivered result
        N-->>P: notice at next tool boundary or idle wake
        P->>T: collect_subagent_results
    else foreground
        W-->>PL: results
        PL-->>P: aggregated result, in input order
    end
```

Rules the pool enforces:

- **Roles.** The nine built-in roles are `explorer`, `planner`, `implementer`,
  `executor`, `tester`, `reviewer`, `documenter`, `verifier` and `researcher`.
  A role supplies a prompt, a completion-evidence rule and a tool allow-list;
  a worker's turns and run time are not limited. Registering a role grants
  nothing: the pool intersects the allow-list with the parent's visible tools
  and capability policy.
- **Isolation of memory.** A worker owns a fresh short-term memory. Its provider
  messages are never appended to the parent's. Its final response is the result
  boundary.
- **Project instructions.** A worker's system prompt carries the parent turn's
  `## PROJECT INSTRUCTIONS` block (SUBAGENT-32), read from the context variable
  the parent's turn bound, after the role, policy and communication sections and
  before the task's own `[ADDITIONAL CONTEXT]`. Siblings of a role therefore send
  identical system text up to the task. The block is guidance and grants nothing.
- **A fork is the parent's request repeated.** A task with `fork: true`
  (SUBAGENT-33) runs as the reserved role `fork`. `PrefixRecorder` wraps the
  parent's transport and keeps its last request that carried tools; at spawn,
  `ForkSource.capture` copies it into a `ForkBase` (system text, tool names in
  order, model, request options, messages). The fork sends the recorded system
  text and tools unchanged and the recorded messages plus one new user message,
  so a provider's prompt cache can serve the history. The recorded request ends
  before the parent's reply, so the open `spawn_subagents` call is never copied.
  The fork's tools are the parent's own, not narrowed; `spawn_subagents` and its
  companions are rebuilt for the fork's depth and lineage with the parent's
  schema, and the fork runs under the parent's policy snapshot. With several
  forks, `ForkWarmup` holds the rest until the first one's request is answered.
- **Evidence.** Success is runtime-observed (`completion_evidence`). A worker
  that only narrates fails at once with a named reason (`missing_mutation`,
  `missing_action`). There is no hidden corrective turn.
- **Routing is per task.** A task may carry its own `model` and `effort`
  (SUBAGENT-28). `spawn_subagents` validates them once, against the session
  provider and `subagents.allowed_models`, and resolves the call-wide value into
  each task; the pool and worker read only the task. Nothing else is a per-task
  option.
- **Another provider is opt-in per profile.** `subagents.provider_profiles` lists
  saved profiles; a task may name one (SUBAGENT-30). `ProviderRouter` resolves it
  through the `/model` path, `spawn_subagents` applies the Safe/Plan/Yolo ceiling
  (network capability) and the worker takes the profile's transport, model and
  request options. Credentials stay in the router's execution settings and
  transport; tasks, prompts, events and fingerprints carry only the profile name.
- **Dependencies are one fan-out only.** A task may name `depends_on` tasks of
  the same call (SUBAGENT-29). The graph is validated before any worker exists
  (cycles, unknown ids, duplicates: `subagents/dependencies.py`). At run time a
  waiting task holds no semaphore slot; it starts when every dependency
  succeeded and receives their results as untrusted context, or fails with
  `dependency_failed`. A dependent's worktree is cut when it starts, so it sees
  what its dependencies applied. It is not a workflow engine: phases, approvals
  and resumption stay in `workflows/`.
- **Policy only narrows.** `subagents/policy.py` snapshots the effective policy
  at spawn. Mode, phase, skill, type and depth restrictions apply.
- **Continuing a finished worker.** `continue_subagent` runs a new attempt of a
  finished worker on its own conversation. Each worker keeps a `WorkerHistory`
  (its short-term memory, trimmed to its window) after every run;
  `SubagentPool.continue_worker` builds the attempt with the retry constructor,
  restores that history into the new worker and narrows the pool's policy by the
  continuing parent's current one. It is bounded by the finished-pool handles
  (`MAX_FINISHED_POOL_HANDLES`) and by the process: no history is rebuilt from
  transcripts, which are redacted, truncated display records.
- **Start and stop hooks.** `subagents/hooks.py` is the contract
  (`SubagentHook`, `StartDecision`, `StopDecision`, `StopEvidence`) and the
  bounded, failure-isolated runner. Hooks are registered in the session's
  `SubagentTypeRegistry` by `SUBAGENT_HOOKS` in a trusted tool-plugin file, so
  they reach every pool, nested pool, workflow phase and background or headless
  session the registry reaches. `SubagentWorker._execute` appends a start hook's
  context to the attempt's first message and, when the run has ended with a final
  answer, runs the stop hooks with the runtime's evidence; a refusal is one extra
  `runner.run()` on the worker's own memory (counted in `turns`, recorded as a
  `hook_decided` transcript line and a `SubagentHookDecided` projection event).
  A pinned workflow worker records a refusal it cannot honour. Hooks return text
  only and never see a policy, so they cannot widen one. lauren-ai's `ToolHook`
  is unchanged; it cannot carry these points (see `docs/guides/hooks.md`).
- **Limits.** `SubagentSettings` in `config.py` bounds depth, tasks,
  concurrency, active pools and workers, and sets `spawn_mode` and `isolation`.

## Communication

One `AgentMessageBroker` belongs to one pool. It is never process-global. A
worker receives bounded, authenticated envelopes; it does not see the parent's
transcript and cannot use a message to change its tool policy. Workers can ask
the parent a question (`answer_subagent` replies) and send updates.

## Notices and the wake

`subagents/delivery.py` is the runtime's channel to a turn. A `NoticeSource`
yields `PendingNotice`s; `JournalNoticeSource` combines four kinds:

| Kind | Read from | Acknowledged by |
|---|---|---|
| `worker` | The journal's undelivered worker results | A journal delivery record |
| `question` | Live pool brokers | The notice's message id in the journal |
| `message` | Worker updates in the journal | The broker and the message id |
| `terminal` | `TerminalManager.unannounced_finished()` | The message id and `TerminalManager.observe` |

A notice has a stable `message_id`, so delivery is idempotent across restarts.
Worker and process text inside a notice is labelled untrusted.

A pool that a restart interrupted is one `worker` notice for the whole pool
(`subagent-pool-interrupted:<pool id>`). It names the workers that finished and
those that did not, and acknowledges every worker of the pool when it is
delivered. Nothing is run again. An orphaned terminal's notice says whether its
process is still running and whether `stop_terminal` may stop it
([11](11-background-sessions-and-terminals.md)).

Delivery happens at a turn's tool boundary ([05](05-agent-turn.md)). When no
turn is running, `TUISession` schedules a wake turn, unless a wake is paused,
a resume is pending, the workflow is paused, or recovery records are open.

A background session wakes the same way, without a UI (SUBAGENT-35). A pool is
non-blocking only in a turn that binds a task owner, a journal and a notice source
(`spawn_mode.resolve_spawn_mode`). `TUISession` binds them for a direct turn. `run_worker`
binds them for every turn of a background session, and only when
`[background] idle_hold_enabled` is on, together with the hold that keeps the worker
alive for the pool (`background/idle_hold.py`, [11](11-background-sessions-and-terminals.md)):
when the agent ends its turn the worker waits for the pool's task, then runs a wake turn
(`_run_direct_turn(wake_key=…)`) that delivers the pending notices through
`deliver_session_background_notices`. `--headless` binds none of them, so its pools are
foreground, and a pool a workflow phase owns is delivered by the phase host, never by the
hold.

Inside a workflow phase, `PhaseSubagentHost`
(`runners/workflow_phase_subagents.py`) binds a phase-scoped source and keeps
the phase alive until its pools are collected.

## Two worktree systems

They solve different problems and share no lifecycle. They do share git
primitives (`WorktreeManager`) and the trusted environment (below).

| | `subagents/isolation.py` | `worktrees/` |
|---|---|---|
| Unit | One worker of one pool, inside a session | One durable worker session |
| Lifetime | The pool | Until integrated or cleaned up; survives restarts |
| Starts from | A snapshot of the parent's current state, uncommitted and untracked files included | A base commit |
| Applies back | `git apply` into the parent's workspace, atomically, in task order | Integration through the coordinator |
| Run by | The pool | `worktrees/coordinator.py` over the background supervisor |
| Used by | `spawn_subagents` | `parallel_code_plan`, scheduled workflows, `agenthicc worktrees` |

`worktrees/` also owns worktree environments (`worktrees/environment.py`):
trusted, reproducible setup commands and named actions, with a per-repository
trust record bound to the manifest's digest. A pool worktree reuses exactly that
trust model and sandbox for its `[[setup]]` steps (`subagents/bootstrap.py`,
SUBAGENT-25), after copying the git-ignored files a project lists in
`.worktreeinclude`; the pool never runs a command the trust record has not
covered, and an untrusted manifest only costs the worktree its setup.

## Links

- `subagents` imports `tools`, `runners`, `result_contracts`, `config`,
  `worktrees`, `security`, `workflows`, `memory`, `effort` and `skills` at module
  level.
- `worktrees` imports `background` and `runners`.
- Guides: `docs/guides/subagents.md`, `docs/guides/parallel-workers.md`,
  `docs/guides/worktree-environments.md`.
