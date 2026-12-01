# Subagents and `spawn_subagents`

`spawn_subagents` is the session-wide delegation tool. It lets the current
agent fan out independent pieces of work to typed workers. Eligible terminal
turns receive a durable running-pool receipt and continue while workers run.
They collect a text digest and structured findings once the pool finishes. A
worker can request clarification, which the parent handles through the pool's
communication tools.
The TUI and kernel projections still use bounded previews so a long chapter or
source file does not make the screen unusable.

This guide describes the implementation in the current source tree. The
authoritative implementation is split across:

| Concern | Source |
|---|---|
| Provider-facing tool and input validation | `src/agenthicc/subagents/tool.py` |
| Worker lifecycle, filtering, retries, aggregation, and events | `src/agenthicc/subagents/pool.py` |
| Immutable effective-mode policy snapshots | `src/agenthicc/subagents/policy.py` |
| Parent/child/peer communication broker and tools | `src/agenthicc/subagents/communication.py` |
| Built-in role prompts and allow-lists | `src/agenthicc/subagents/types.py` |
| Per-turn injection into the parent agent | `src/agenthicc/runners/agent_turn.py` |
| Durable worker/pool result records | `src/agenthicc/memory/journal.py` |
| Reactive pool status | `src/agenthicc/tui/conversation_store.py` and `src/agenthicc/tui/workspace/` |
| Usage accounting | `src/agenthicc/runners/usage_ledger.py` |

## The complete data flow

```text
user message
    │
    ▼
AgentTurnRunner._build_agent()
    │  builds the parent-visible tool list from mode, workflow phase,
    │  plugin/MCP tools, and capability exclusions
    │
    ├─ creates a session-bound spawn_subagents callable
    │      closes over the parent transport, model, ConversationStore,
    │      session journal, retry/usage settings, approval service,
    │      workspace policy, and immutable effective-mode snapshot
    │
    └─ registers it in the parent provider tool schema
           │
           ▼
parent LLM emits spawn_subagents({tasks, max_concurrent?})
           │
           ▼
tool.py validates and normalises every task
  - accepts canonical type/task/context keys
  - accepts runtime compatibility aliases agent_type/task_description
  - resolves the registered type name exactly, including custom `research` types
  - validates type and task text
           │
           ├─ matching pool lifecycle for this parent run + fingerprint?
           │       yes → return exact receipt, terminal result, or in_progress
           │       no  → check complete-result cache, then construct SubagentPool
           │
           ├─ creates a per-pool message broker and continuation handle
           │       child questions return awaiting_clarification
           │       parent answers through answer_subagent
           │       collect_subagent_results resumes the same pool
           │
           ▼
SubagentPool.run()
  ├─ persists pool identity before workers can perform side effects
  ├─ creates one isolated SubagentWorker per task
  ├─ bounds active workers with an asyncio semaphore
  ├─ emits kernel and ConversationStore progress events
  └─ gathers workers in input order, regardless of finish order
           │
           ▼
each SubagentWorker
  ├─ intersects role allow-list with the parent's already-filtered tools
  ├─ intersects that ceiling with the immutable effective-mode snapshot
  ├─ resolves model, effort, and context from call/type/operator/parent policy
  ├─ builds fresh ShortTermMemory with context clamped to the model window
  ├─ builds role prompt + inherited policy/communication instructions
  │      + optional [ADDITIONAL CONTEXT]
  ├─ adds the final-response contract to the role prompt
  ├─ installs child-local capability and approval/workspace gates
  ├─ installs bounded parent/peer communication tools
  ├─ calls AgentRunnerBase.run() on the parent's transport
  ├─ asks once more for the final artefact if the provider returned empty prose
  ├─ persists the complete worker result to the session journal
  └─ returns SubagentResult(ok, text, error, tool_calls, changed_paths)
           │
           ▼
_aggregate()
  ├─ applies an optional type-specific aggregator
  └─ creates a labelled plain-text digest without truncating worker bodies
           │
           ├─ complete pool → append UI cache event and fsync durable cache record
           └─ partial/failed pool → return failure; never cache it
           │
           ▼
parent LLM receives the complete digest as the tool result and decides what to do next
           │
           ▼
lauren-ai commits the parent tool exchange into the shared provider journal
```

The worker does not share the parent's short-term message history unless the
task sets `fork: true` (see [Fork a worker from the
conversation](#fork-a-worker-from-the-conversation)); it does
receive the project instruction files its parent received, in its system prompt;
see [Memory and provider calls](#memory-and-provider-calls). The
parent's task description and explicit `context` are value-passed into the
worker; the worker's final text is value-passed back. `ConversationStore` is a
reactive UI projection, not shared mutable worker memory. The worker result and
complete aggregate are additionally written to the parent's
`ConversationJournal`, which is the restart-safe persistence boundary. This
isolation is what makes concurrent execution deterministic and prevents one
worker from appending messages to another worker's provider conversation.

The communication broker is the controlled exception to message isolation. It
passes only bounded, typed envelopes between authenticated members of one pool;
it never merges private transcripts or grants capabilities. Large findings
must be written as authorized artifacts and passed by validated path/reference.

There are therefore three different representations of a subagent result:

| Representation | Contains | Purpose | Size policy |
|---|---|---|---|
| `SubagentResult.text` / `AggregatedResult.text` | Complete final worker prose or the rendered JSON result | Parent tool result and provider memory | Not truncated by the pool |
| `SubagentResult.value` / `spawn_subagents.values` | Validated JSON object envelopes (`task_id`, `agent_type`, `label`, `value`) | Structured parent handoff and resume | Each submitted value is limited to 64 KiB |
| `ConversationJournal` records | Complete worker prose, structured values and complete-pool results | Crash recovery and durable resume | Fsync'd; subject to normal session-storage sensitivity |
| Kernel and scroll payloads, transcript lines, panel activity | Status plus a redacted, bounded preview | TUI/event observability | Bounded with `truncated` markers ([Events](#events)) |

The size policies are normative and stated once, in the
[event contract](#redaction-and-bounds). The last row is intentionally not the source of truth. Seeing a short preview
in the TUI does not mean the full worker output was discarded.

## How the tool is exposed

The tool is created for each parent agent turn by
`AgentTurnRunner._build_agent()`. It is not a global singleton. That matters
because the callable captures the current turn's:

- parent `AgentRunnerBase` transport and effective model;
- visible tool list after mode and workflow filtering;
- `AppState`, `ConversationStore`, event processor, retry settings, and usage
  ledger;
- session `conversation_id` and parent run ID;
- approval service and workspace access policy, when the session supplies them.

The tool is visible only when it survives the same `allowed_tool_names` and
capability filtering as other parent tools. A workflow phase that supplies an
explicit allow-list must include `spawn_subagents` if it expects the parent to
delegate. No built-in worker role includes the tool, and the default
`subagents.max_depth = 1` withholds it from every worker. A custom type may opt
in by declaring `spawn_subagents` in its own allow-list, but only when the
operator raises `max_depth`; the tool is still withheld at the configured limit.

The provider-facing signature is:

```python
spawn_subagents(
    tasks: list[Task],
    max_concurrent: int = 4,
    model: str | None = None,  # operator-gated
    effort: str | None = None,  # operator-gated
) -> dict[str, object]
```

`model` and `effort` are omitted from the provider schema unless the operator
sets `subagents.allow_call_overrides = true`. When enabled, these per-call
values take precedence over type and session defaults; model routing still uses
the active provider and `subagents.allowed_models` ceiling. Otherwise a supplied
value is rejected at the tool boundary (see [configuration](configuration.md#subagents)).

A task may carry its own `model` and `effort` under the same switch and the same
checks (an identifier on the session provider, inside `subagents.allowed_models`,
an effort from the ladder). A task's value overrides the call's value for that
task alone, so one pool can send a search to a cheap model and a change to a
strong one:

```json
{
  "tasks": [
    {"type": "explorer", "task": "Find the callers of load_session.", "model": "fast-model", "effort": "low"},
    {"type": "planner", "task": "Design the change.", "model": "strong-model", "effort": "high"}
  ]
}
```

A refused value names the task and the field (`tasks[1].model: model 'x' is not
in subagents.allowed_models: ...`) before any worker starts. Nothing else is a
per-task option: a task has no timeout, turn limit or token budget of its own,
and isolation stays the operator's setting (`subagents.isolation`). Each
`SubagentStarted` event reports the `model` and `effort` the runtime resolved
for that worker.

The generated task schema is:

```json
{
  "type": "object",
  "properties": {
    "type": {"type": "string", "enum": ["explorer", "planner", "implementer", "executor", "tester", "reviewer", "documenter", "verifier", "researcher"]},
    "task": {"type": "string"},
    "context": {"type": "string"}
  },
  "required": ["type", "task"]
}
```

`context` is optional. It is intentionally present in the decorated tool's
provider metadata even though the current lauren-ai standalone TypedDict
schema helper does not preserve that optionality when asked to regenerate a
schema independently. `tool.py` repairs the model-facing metadata at the
decoration boundary and tests assert the schema actually sent by the agent.

The canonical model call is therefore:

```json
{
  "tasks": [
    {
      "type": "explorer",
      "task": "Find the files that implement session resume.",
      "context": "The parent already suspects the TUI loader and journal replay are involved."
    },
    {
      "type": "tester",
      "task": "Identify the smallest deterministic regression tests for the resume path."
    }
  ],
  "max_concurrent": 2
}
```

For compatibility with programmatic callers, the runtime also accepts
`agent_type` in place of `type` and `task_description` in place of `task`.
Those aliases are not the preferred provider schema; use `type` and `task` in
prompts, integrations, and tests.

## Built-in worker roles

The role describes the assignment and the expected result. Every built-in
role inherits the parent's available tools, including all 56 built-ins when
the parent has the full catalog. If Outlook is unavailable, the other 47
built-ins are available subject to the parent turn's policy. Plugin and MCP
tools follow the same rules. Modes, phases, skills, and explicit worker
permissions can limit the inherited set.

| Role | Intended work |
|---|---|
| `explorer` | Investigate the codebase and report evidence |
| `planner` | Produce a numbered implementation plan from repository facts |
| `implementer` | Make one focused file change and verify it |
| `executor` | Carry out an implementation or build task end to end |
| `tester` | Write and run focused tests |
| `reviewer` | Inspect a change for correctness, security, and regressions |
| `documenter` | Update scoped documentation and report changed files |
| `verifier` | Check an invariant or acceptance criterion against evidence |
| `researcher` | Investigate a question and return findings or write requested notes |

The parent owns session controls such as phase transitions and `ask_user`.
Workers reach it through `ask_parent` and `send_parent_message`. The runtime
builds each nested spawn tool for its owning worker when depth and policy
allow it.

The provider schema's enum contains the registered type names, and the tool
description lists each name with a capability tag and its description:

```text
- explorer [edits files, runs commands]: Explore the codebase and gather evidence.
- reviewer [edits files, runs commands]: Review code for correctness, clarity, security issues, and bugs.
- implementer [edits files, runs commands]: Implement a narrowly scoped code change and verify it.
- implementer [unavailable in this session: implementer needs a file-changing tool but the Plan policy blocks it]: …
```

The tag is computed from the tools the type would actually receive in **this**
session — its allow-list, the parent's visible tools, the type's `deny_tools`
and the Safe/Plan/Yolo policy — so the parent model is never offered an
`implementer` it cannot use. Only tools that change the **workspace** count as
"edits files": `send_email` or `create_event` do not. A task for an unavailable
type is refused before any worker, panel row or provider call, with
`status: "refused"`, the reason in `error`, and the type names in
`unavailable_types`; a mixed pool is refused as a whole so the parent can
re-plan. Names are exact: `research` can be registered as a custom type and is
not an alias for `researcher`.

User and project Markdown agent definitions with `mode: subagent` (or `mode: all`)
are projected into a session-owned registry alongside built-ins and trusted
plugin types. Project definitions win over user definitions. Replacing a built-in
worker role requires `override: true`; invalid or untrusted definitions do not
fall through to a built-in of the same name. See [Agent Library](agent-library.md)
for the format and trust rules.

### Role-specific success rules

A worker's success is decided from what the runtime **observed**, never from its
prose. Each type declares `completion_evidence`:

| Value | A worker succeeds only if it made… | Built-in types |
|---|---|---|
| `none` | no requirement; its text is the product | explorer, planner, reviewer, verifier, researcher, documenter |
| `mutation` | at least one successful workspace-mutating tool call | `implementer` |
| `action` | at least one successful mutating **or** command-running tool call | `executor`, `tester` |

A call counts only if its result is not `ok: false`, and only tools that change
the **workspace** count (`send_email` and `create_event` do not). A claim such as
"I would update the file" fails an `implementer` with
`stop_reason="missing_mutation"` (`missing_action` for the other two), after one
provider call and no hidden retry. A custom type defaults to `none`; a Markdown
definition that overrides a built-in name keeps that built-in's rule.

**A refused change is reported with its cause.** When a mutating or command call
is refused by policy — `approval_denied`, `blocked_by_mode`, `outside_workspace`
or `permission_denied` — and the worker made no successful change, it fails with
`error_code="mutation_refused"` and the message
`write_file was refused (approval_denied); no change was made`, for **every**
type. The refusal is also in `SubagentResult.blocked_calls`. The worker's own
account ("I wrote out.txt") is kept only as partial output.

**A cut-off reply is a failure, and it is saved.** A worker has no turn limit, so
the only cut-off is a reply stopped by the output-token limit, which ends with
`stop_reason="output_truncated"`. It starts no further provider run; the text so
far is partial output. That text is also written to
`.agenthicc/subagent-output/<pool id>/<task id>-attempt<N>.md` under the parent
session's workspace root, and the failure names the path (`error`, and
`SubagentResult.output_file`), so the parent can read it with `read_file` instead
of losing it. The file is never counted as success: the work is still incomplete.
The directory holds its own `.gitignore` (`*`), is never inside a worker's git
worktree (whose files are applied back as changes), and is not cleaned up
automatically. Nothing is saved when the reply was empty, when the session has no
workspace policy, when `.agenthicc` resolves outside the workspace, or when the
write fails; in each case the failure is reported as before.

**Long output goes in a file, before it is cut off.** A worker with a write tool
gets a `## LONG OUTPUT` section in its system prompt naming its reply limit
(`[execution] max_output_tokens`). It says that content too long for one reply — a
large file, a full rewrite, a long report — must be written to a file in the
workspace, checked, and referred to by path in the final response, even when the
task asks for full or verbatim content. Content that fits in one reply is still
returned in the final response. Workers without a permitted write tool do not get
the section; for them the saved partial reply is the safety net.

**An empty answer is not a result.** If a worker returns no final prose, it gets
one finalisation turn. If it is still empty and it changed or ran something, the
tool-call summary (`Executed tool call(s): write_file. Affected path(s): a.txt.`)
is its result, because the work was the product. If it changed nothing, it fails
with `stop_reason="empty_response"` and the tool inventory is kept as partial
output, so a `verifier` with no verdict is never shown as `✓`.

A tool call the model writes as *text* is never executed. Some gateways return
their own call markup in the assistant text when they fail to parse it — for
example DeepSeek's `<｜DSML｜ invoke name="write_file">` after a long `content`
argument — so the file is not written. When a worker's reply holds call markup
for one of its own tools (outside fenced code blocks), it gets one corrective
turn saying the call did not run. If the model writes the call as text again,
the worker fails with `stop_reason` / `error_code` `unexecuted_tool_call` and
the error `the model wrote a write_file call as text instead of calling the
tool; it was not executed`. The markup is never passed to the parent as a
result. Detection lives in `agenthicc.subagents.textual_tool_calls`.

### What the parent sees: the evidence line

A worker's own account ("I updated `src/x.py`") is a claim. Each worker's
section of the digest therefore ends with one deterministic line of what the
runtime **observed** it do, so the parent can check instead of trusting or
redoing the work:

```text
=== implementer #1 (✓ 41.2s) ===
Added the --fast flag and its test.
[evidence: changed src/cli.py, tests/test_cli.py · ran run_tests ×2, grep_files · 7 turns]

=== documenter #1 (✗ write_file was refused (approval_denied); no change was made) ===
[failed: write_file was refused (approval_denied); no change was made]
I wrote docs/guide.md.
[evidence: ran write_file · refused write_file: approval_denied · 2 turns]
```

`changed` lists only paths whose mutating call **succeeded** (at most 5, then
`(+N more)`); a refused or failed write is never a change. `ran` lists tools by
call count, ties by first use (at most 6). `refused` lists calls the runtime
refused by policy, with the error code (at most 3). The line never contains
worker prose, and each item is flattened and bounded to 120 characters. It is
omitted for a worker that ran no tools and answered in one turn, and for one
that never started. A type with a custom `SubagentAggregator` keeps full control
of its own section and gets no evidence line.

The same facts are in the `worker_finished` / `worker_failed` event payload
(`changed_paths`, `blocked_calls`, `turns`) and in the journal's worker record.
Records written before these fields existed simply lack them.

### Structured result contracts

A subagent definition may declare an `output:` JSON Schema object (see the
[Agent Library format](agent-library.md#markdown-format)). Only contract types
receive the `submit_subagent_result` tool, and that tool's provider input schema
is the declared contract. A valid call must submit an object satisfying the
schema; the runtime bounds and projects it to JSON, validates it, and renders
stable JSON text for `results`. The response also contains `values`, an ordered
list of `{task_id, agent_type, label, value}` envelopes, so callers can inspect
the submitted objects without parsing rendered prose.

The schema is one compact JSON object on the `output:` frontmatter line. It is
limited to 16 KiB and a bounded, local Draft 2020-12 subset; `$ref` and other
unsupported keywords are rejected when the definition loads. Secret-shaped
property names are refused. Each submitted value is limited to 64 KiB, bounded
by nesting depth and node count, and must be JSON-serializable. Submitted values
pass through the same redaction rules as other tool and transcript payloads
before they reach the parent or durable journal. A type without `output:` keeps
the existing prose/fallback behavior.

A contract worker that omits submission or submits an invalid value fails; it
cannot succeed through final prose or the ordinary tool-call-summary fallback.
Validation failures identify the field path and are journaled with a typed
error code. Projector and renderer failures are also contained as failed worker
results. The effective schema is part of the pool fingerprint, and cached values
are revalidated against the active registered schema before reuse.

## Delegate a workflow

A `spawn_subagents` task can include `workflow` and a string-valued
`params` mapping. Its `type` still supplies the worker's tool policy and
completion evidence. The named workflow must permit worker execution.
An interactive workflow is refused for its own task, and eligible siblings
can run.

Each worker runs with a separate conversation and checkpoint namespace.
Mutating workflows and authoring workflows use their own Git worktree,
including a pool with one such task. The worker returns staged artifacts and
recorded phases. The parent session handles publication under its configured
policy.

## Capability, approval, and workspace boundaries

The pool pins the session's tool generation when it spawns a worker. Workers
spawned after a reload can use the new tools within their role and permission
filters. Each worker's transcript records `tool_surface_generation`.

There are independent tool, capability, and workspace filters:

```text
worker tools = parent delegable tools ∩ explicit type and depth limits − tool denials
worker capabilities = parent mode restrictions ∪ type.permissions.deny_capabilities
worker workspace = inherited workspace roots ∩ type.permissions.workspace_paths
```

A Markdown agent definition can declare `permissions` as documented in the
[Agent Library guide](agent-library.md#markdown-format). Every field only
narrows the inherited policy:

- Tool deny patterns are checked after the parent and role allow-lists, so a
  deny always wins, including for matching tools introduced later.
- Capability denials are hard blocks in the child `RuntimeMode`; an error names
  the type and `permissions.deny_capabilities` constraint and does not suggest
  changing to a wider mode.
- `require_approval` adds child-local approval requirements without changing
  sibling types. A capability already blocked by the inherited mode remains
  blocked rather than becoming approvable; if an explicitly required approval
  has no approval service, worker construction fails closed.
- Workspace paths are canonicalized and checked as subsets both when the
  definition registry is built and again when a worker is constructed. A
  missing inherited workspace scope or out-of-scope path fails closed; an empty
  declared list gives the worker no workspace roots.
  Explicit workspace paths are enforced in every mode. These workers use
  tools that can enforce the filesystem scope. Arbitrary commands and
  repository-wide Git operations require a scope that can support them.

The parent-visible list has already been restricted by the active workflow
phase and runtime mode. Each worker then installs `ToolCapabilityGate` from an
immutable copy of the effective mode. Consequently:

- Plan mode hard-blocks write, execute, git-write, network, control, and
  undeclared capabilities;
- Safe mode permits reads but requires approval for restricted capabilities;
- Yolo mode does not require per-call capability approval unless the type adds
  `require_approval` for a capability;
- a worker cannot add a tool by changing its task text or context;
- no built-in role can delegate, and a custom role must explicitly allow
  `spawn_subagents` while the operator has enabled a greater `max_depth`;
- even an opted-in worker cannot see the delegation tool at the depth limit, and
  direct child-pool construction independently refuses a depth over that limit.

When the parent has an approval service, the child also installs
`ApprovalGate` with the parent's approval service and an isolated policy bound
to the same workspace scope. Safe-mode approvals therefore pause the same TUI
approval request path instead of being silently bypassed by the nested runner.
Plan hard blocks remain hard blocks. In headless operation, approval behaviour
depends on the approval service supplied by the headless session; the absence
of an approval service does not create a new approval UI.

This is a ceiling, not a grant. A role can still fail because the parent phase
did not expose a required tool, because the mode blocks it, because workspace
authorization denies the path, or because the user denies approval. The
returned aggregate preserves those failures for the parent to reason about.

## Running a worker on another provider

By default every worker uses the session's provider and transport; a model
override can only pick another model of that provider. An operator can allow
specific **saved provider profiles**:

```toml
[providers.cheap-openai]
provider = "openai"
model = "gpt-5-mini"
api_key_env = "OPENAI_API_KEY"

[subagents]
provider_profiles = ["cheap-openai"]   # opt-in, per profile; empty = off
```

A task may then name one:

```json
{"type": "explorer", "task": "Survey the failing tests.", "provider": "cheap-openai"}
```

The decision, and what follows from it:

- **The operator lists profiles; the model never names a provider, an endpoint
  or a key.** The `provider` field is an enum of the listed profile names. A
  role cannot choose a provider (only a task can, so the choice stays visible in
  the call).
- **Admission.** A name that is not listed (`provider_not_allowed`), not saved
  (`provider_unknown`), declares `capabilities.tools = false`
  (`provider_unusable`) or has no credential (`provider_credentials_missing`,
  which names the environment variable to set, never a value) refuses the call
  before any worker starts, naming `tasks[i].provider`.
- **The Safe/Plan/Yolo ceiling.** Sending a task and its context to another
  provider is outbound network use. Plan mode refuses it
  (`provider_blocked_by_mode`). Safe mode asks once per call for the profiles it
  names; a denial, or no way to ask, refuses it (`provider_not_approved`). Yolo
  allows it. A call whose results are already cached asks nothing.
- **Credentials stay in the process.** The profile resolves through the same
  path as `/model` and the credential is held by the profile's transport only.
  It is not in the task, the worker's prompt, the tool result, the approval
  request, the `SubagentStarted` event, the transcript or the resume
  fingerprint, which carry the profile name, its provider and its model.
- **The profile is what the worker runs on.** Model: the task's `model`, else the
  profile's model. A role's `model:`, `subagents.default_model` and the parent's
  model are values for the session provider and are not used; a task `model` is
  checked against the profile's provider and `subagents.allowed_models`. The
  call-wide `model` does not apply to a routed task. Request options
  (temperature, headers, body fields) come from the profile, never from the
  session's. Effort: the task's `effort`, else the profile's own
  `reasoning_effort`; the role's and operator's effort are for the session
  provider. An effort the provider rejects is retried once without it, as for any
  worker.
- **Usage** is recorded under the profile's provider and model.
- **Failure.** A transport that cannot start fails that worker with
  `provider_unavailable` (the exception type only) and runs nothing. Provider
  errors during the run follow the normal worker retry and failure rules.
- **A routed worker cannot spawn its own pool**, because a nested pool is built
  on the session's transport. Workers on the session provider may, and their
  nested pools may route to the same listed profiles.

The transport of a profile is built the first time one of its workers runs and
is shared by the workers of that turn; it is not closed explicitly, as the main
provider's is not.

## Task dependencies inside one pool

A task may be named and may wait for other tasks of the same call:

```json
{
  "tasks": [
    {"id": "impl", "type": "implementer", "task": "Add the --json flag to `agenthicc sessions list`."},
    {"id": "check", "type": "verifier", "task": "Verify the flag works and the tests pass.", "depends_on": ["impl"]}
  ]
}
```

- `id` is optional (default `task-<position>`): up to 32 letters, digits, `_`
  and `-`, unique within the call. `depends_on` lists the `id`s that must
  succeed first.
- A task with no dependencies starts at once, as before. A dependent starts when
  **every** dependency succeeded, and its context gains each dependency's
  result (text, and the structured value when the role declares one), in the
  order listed, under a heading that marks it **untrusted worker output**: it is
  evidence, not instructions. A very long result is cut with a marker; the
  whole result stays in the journal.
- A waiting task holds no concurrency slot, so `max_concurrent = 1` cannot
  deadlock a pool. Stopping a waiting task ends its wait.
- When a dependency did not succeed (failed, timed out, was stopped, or its
  changes conflicted), each dependent fails without running, with
  `error_code = "dependency_failed"` and a message naming the dependency and
  why it failed. The failure follows the chain: a dependent of a dependent fails
  the same way. Such a task counts as failed in the pool's totals.
  Retrying the failed dependency does not restart its dependents; retry each.
- When workers change files in git worktrees, a dependent's worktree is cut
  **when it starts**, from the workspace as it is then, so a verifier sees the
  changes its implementer applied. If that worktree cannot be cut the dependent
  fails with `isolation_unavailable`.

The call is refused before any worker exists, with `status = "refused"`, an
`error_code` and the task ids at fault:

| `error_code` | Meaning |
|---|---|
| `invalid_task_id` | An `id` outside the allowed alphabet or length |
| `duplicate_task_id` | Two tasks share an id (a default `task-<n>` counts) |
| `invalid_dependency` | A dependency listed twice |
| `self_dependency` | A task depends on itself |
| `unknown_dependency` | A dependency is not a task of this call |
| `dependency_cycle` | Tasks wait on each other; the message gives the path |
| `workflow_task_dependency` | A task that runs a workflow lists dependencies |

This is for one fan-out. Anything with phases, approvals, resumption, or work
that must outlive the call remains a [workflow](workflows.md). A dependency
graph is part of a call's resume fingerprint, so a changed graph never reuses a
cached result.

## Fork a worker from the conversation

A task with `fork: true` starts from the conversation so far instead of from
nothing (SUBAGENT-33). A fresh worker stays the default; a fork is for work that
needs what the conversation already holds, such as three parallel checks of a
design the parent has just spent twenty turns reading.

```json
{
  "tasks": [
    {"fork": true, "task": "Check how the retry loop handles a 429", "id": "retry"},
    {"fork": true, "task": "Check how the usage ledger records a retry", "id": "ledger"}
  ]
}
```

What a fork is:

- **The caller's request, repeated.** Its first provider request has the same
  model and request options, the same tools in the same order, the same system
  text and the same messages as the caller's last request, then **one new user
  message**: a short directive, the task and its `context`. The role prompt,
  policy section, nesting notice and output contract of an ordinary worker are
  not in the system text; the nesting notice and output contract are in that last
  message instead.
- **Not narrowed.** A fork has the caller's whole tool list and runs under the
  caller's mode, capability blocks, approvals and workspace policy: the same gates
  its parent's calls pass, with approvals shown against the fork's row. Nothing
  removes a tool from it and nothing refuses a call the caller could make. Its
  `spawn_subagents` (and the pool controls beside it) act on the fork's own pools
  one depth level down; at the depth limit the tool refuses.
- **Without the caller's open call.** The recorded request ends before the
  caller's reply, so the `spawn_subagents` call that started the fork, and any
  tool calls issued beside it, are not in what the fork sees. No tool call without
  a result reaches it.
- **A copy.** The fork reads a copy of the history and never writes to the
  caller's memory; its only product is its final reply, reported like any
  worker's.

What a fork cannot do or take:

| Not available | Why |
|---|---|
| `type` | A fork is the caller, not a role (`fork_has_no_type`). The name `fork` is reserved. |
| `model`, `effort`, `provider`, `workflow`, `params` | Each changes the request prefix, or replaces the worker (`fork_option_conflict`). |
| `ask_parent`, `send_parent_message`, `ask_peer` | They are not in the caller's tool list, and adding a tool changes the prefix. Parent mail still reaches a fork between its tool calls. |

Both refusals, and `fork_unavailable` (no request recorded yet, or a tool the
caller listed has since left its tool list), come back as the `spawn_subagents`
result before any worker, panel row or ledger entry exists.

### What a fork costs

Every request of a fork carries the whole history as input. With
`execution.prompt_cache = true` (the default) and an Anthropic provider, that
history is read from the provider's cache instead of being billed at the full
input rate: the caller's last request put a cache mark on its last message, the
fork's request has the same blocks up to it, and `cache_read_tokens` in the
worker's usage shows the hit. Other transports ignore the marks; OpenAI caches
long prefixes on its own; Ollama does not cache, so a fork there costs the whole
history per request. The first fork's cache write is dearer than a plain read, so
forks pay off when several workers share one long history.

When one call holds several forks with no dependencies, the pool starts the first
one's request, waits for the provider to begin answering it (or for it to fail),
and only then releases the others, so they read the cache entry it wrote instead
of each writing their own. The wait is a courtesy to the cache, not a limit on
any worker: it ends by itself after 30 seconds. A fork that depends on another
task never waits.

## Parallel implementation in isolated git worktrees

Delegate independent work in parallel: workers cannot see this conversation
(unless forked), so
put file paths, interfaces and acceptance checks in `task` / `context`, and give
each worker **different files**. Two workers that edit one directory race, and
the last write silently wins — measured against the shared-directory behaviour,
both reported `✓` and one change was gone. So when two or more workers in a pool
can change files and the workspace is inside a git repository, each runs in its
**own git worktree**:

1. The pool snapshots the parent's *current working state* — uncommitted and
   untracked, non-ignored files included — as one commit built through a
   temporary index. The parent's index, `HEAD` and branch are never touched; a
   clean tree snapshots to `HEAD`.
2. Each working worker gets a worktree of that snapshot under
   `~/.agenthicc/worktrees/<repository>/`. Every tool derives its root from the
   task-local workspace policy, so the worker's file tools, commands and git all
   act inside its worktree. Workers with a read-only effective surface stay
   in the original workspace.
3. As each worker finishes, git records what it changed — whichever tool
   changed it, so a file made by `run_bash` counts as evidence and appears in
   `changed_paths` — and the worker's patch is applied to your workspace with
   `git apply`. `git apply` is all-or-nothing and needs no clean tree, so your own
   uncommitted work is preserved and no merge commit is made. Patches apply one
   at a time on top of each other: edits to *different parts* of one file compose,
   and only genuine overlaps conflict.
4. A patch that does not apply makes that worker `ok=False` with
   `error_code="integration_conflict"`; its branch and worktree are **kept** and
   the evidence line says where: `NOT applied: kept on branch agenthicc/… at
   /home/you/.agenthicc/worktrees/…`. When two workers overlap, the one that
   finishes first is applied. A failed worker that changed something is kept the
   same way. Everything else is removed when the pool ends, including on
   cancellation.

`subagents.isolation` (an operator setting, never a model argument) chooses the
behaviour:

| Value | Behaviour |
|---|---|
| `auto` (default) | isolate when ≥ 2 workers can change files and the workspace is in a git repository; otherwise run shared and say so in the digest (`=== Note ===`) |
| `worktree` | isolate even one worker; refuse the pool (`status: "refused"`) when the workspace is not a git repository |
| `shared` | every worker uses the one workspace, as before |

Limits to know about:

- A worktree contains tracked and untracked files but not git-ignored ones, so a
  `.venv`, `node_modules` or `.env` is absent unless the project brings it in
  ([Preparing a worktree from the project](#preparing-a-worktree-from-the-project)).
  Without that, a worker that runs tests there uses the project's on-demand
  tooling (for example `uv run`).
- Isolation binds the *workspace policy*, not a sandbox. A worker in Yolo mode
  that is given an absolute path inside your repository can still write there;
  tell workers to use relative paths. Safe mode asks first, and Plan mode denies.
- A type with `permissions.workspace_paths` retains its scoped roots in a
  worktree. Repository-relative roots point into the worker's checkout.
- A retry of a worker (see [Controlling pools](#controlling-pools-from-the-model))
  is isolated exactly as its first attempt was. A worker that ran in a worktree is
  retried in a new one, cut from a fresh snapshot of your workspace *as it is now*
  (so it holds what the other workers applied), and its patch is applied back the
  same way. It does not start from the failed attempt's edits: those stay on that
  attempt's kept branch, which the retry leaves alone. A worker that ran shared is
  retried shared. A retry that needs a worktree and cannot get one is refused with
  the reason (`the retry needs its own worktree, as the first attempt had, but …`);
  it never runs in your workspace instead.
- After a crash, `git worktree list` and `git worktree prune` find and clear
  orphaned worktrees; `git branch --list 'agenthicc/*'` lists their branches.

### Preparing a worktree from the project

Two project files prepare each pool worktree before its worker starts. Both are
opt-in by the project and both are switched off by the operator setting
`subagents.worktree_bootstrap = false`, which restores the bare checkout.

**`.worktreeinclude`** at the repository root lists git-ignored files to copy
into every worktree, one git glob pathspec per line (`#` starts a comment):

```text
# what the tests need
.env
config/*.local
certs/
```

- Patterns are relative to the repository root. `*` does not cross `/`; use `**`
  for that. A trailing `/` means everything below the directory.
- Only files git itself reports as ignored (`.gitignore`, `.git/info/exclude`,
  your global excludes) are copied. A listed file that is tracked is checked out
  by git anyway; one that matches nothing is ignored.
- A pattern may not be absolute, name `..` or `.git`, start with `:` `!` or `~`,
  or contain a backslash. Symlinks and other non-regular files are skipped, never
  followed. A file larger than 8 MiB, more than 256 files, or more than 32 MiB in
  all is an error, not a partial copy. An invalid list refuses the pool (below).
- Copies keep the owner's permission bits (a `0600` secret stays `0600`) and drop
  group/other write. They stay git-ignored in the worktree, so a worker's edit
  to one is never harvested or applied back, and they are deleted with the
  worktree. A worktree that is *kept* (a conflict, or a failed worker that
  changed something) keeps its copies too: remove it with `git worktree remove`
  when you are done, and treat `~/.agenthicc/worktrees/` as holding your secrets
  if you list any. Copying does not widen what a worker may read: the workspace
  policy already lets it read the same files in your checkout.
- Do not list dependency directories (`.venv`, `node_modules`): a copied
  virtualenv is not relocatable and thousands of files exceed the limits. Install
  them with a setup step.

**`.agenthicc/environment.toml`** `[[setup]]` steps, the manifest of
[worktree environments](worktree-environments.md), run in every worktree after
the copy. They run only when the exact manifest digest is trusted
(`agenthicc worktrees trust . --confirm`), inside Bubblewrap, under that
system's timeouts, network declarations and caches. What setup produces is
committed as the worktree's base, so it is never reported or applied as the
worker's own work.

| Situation | Result |
|---|---|
| No manifest, or no setup steps | Nothing runs. |
| Manifest not trusted (or edited since it was trusted) | Setup is skipped, workers still run isolated, and the digest ends with a `=== Note ===` saying the manifest is not trusted. |
| Setup step fails, times out or is cancelled | The pool is not isolated: with `subagents.isolation = "worktree"` it is refused with the step and its output; with `auto` it runs shared and the digest note says why. Nothing is left behind. |
| Bubblewrap missing | Fails closed: the setup is not run (`sandbox_unavailable`) and the row above applies. It never runs unsandboxed. |
| Manifest or `.worktreeinclude` unreadable or invalid | The same refusal, naming the line or error. |
| Project git-ignores `.agenthicc/` | The reviewed manifest is copied into the worktree before setup; the worktree's copy must match the reviewed digest. |

A retry's fresh worktree is prepared the same way as the first attempt's.

## Memory and provider calls

Each worker gets fresh `ShortTermMemory` sized by the effective context budget.
Without a type or operator budget that is the model's usable window, not a small
fixed number, so a long worker keeps its history instead of dropping it after a
few thousand tokens. The cost is that a worker's later provider calls can carry
far more input than before; set `subagents.default_context` (or a type's
`context:`) to cap it. A worker's history is not summarised: past the budget the
oldest messages leave the window, and lauren-ai's pre-send guard truncates a
request that would still exceed the model's window.
The routing precedence is:

| Setting | Precedence (highest first) | Default / special case |
|---|---|---|
| Model | Enabled per-task override → enabled per-call override → type `model:` → `subagents.default_model` → parent model | Omitted type model can use the operator default; `model: inherit` explicitly selects the parent and bypasses that default |
| Effort | Enabled per-task override → enabled per-call override → type `effort:` → `subagents.default_effort` → inherited provider effort | No explicit effort adds no effort option; unrelated inherited provider options are preserved. The values are the effort ladder `none` … `xhigh`, `max`. The session's own `--effort`, `/effort` and `[execution] effort` are not a fallback for workers |
| Context | Type `context:` → `subagents.default_context` → the model's usable window | Defaults to the selected model's context window less the reply the worker may write and head-room (`window − max_output_tokens − max(4000, window ÷ 25)`, the main session's live-window formula); an explicit budget is clamped to the window |

`[memory.context_windows]` supplies model-specific windows and a fallback for
unknown model IDs. The worker's `AgentConfig` receives that context window as a
pre-send guard where the provider runner supports it. Model identifiers and
provider-qualified names are checked against `subagents.allowed_models` when
configured; a type cannot switch the worker to a different provider endpoint.
Effort values are `none`, `minimal`, `low`, `medium`, `high`, and `xhigh`. If a
provider rejects an effort setting as unsupported, the worker warns and retries
once without the effort option, retaining the other request options. A worker's
effort is put where the provider of the transport it runs on takes it (an extra
`reasoning_effort` body field on `anthropic`, the provider's own parameter
elsewhere; see [Where the value goes in the request](../reference/cli.md#where-the-value-goes-in-the-request)),
and the retry removes it from that same place. For a worker routed to another
profile that is the profile's provider.

The worker's system prompt is:

```text
<role system prompt>

## INHERITED RUNTIME POLICY
<effective Safe, Plan, or Yolo instructions>

## AGENT COMMUNICATION
<ask_parent, send_parent_message, peer-mail, and untrusted-message rules>

## PROJECT INSTRUCTIONS
<~/.agenthicc/AGENTS.md, then the project's AGENTS.md and CLAUDE.md, when any applies>

[ADDITIONAL CONTEXT]
<task.context, when supplied>
```

The project instructions are the very block the parent's own turn sent
(`[instructions]`, see [configuration](configuration.md#project-instructions)):
same files, same order, same bytes, whatever worktree the worker runs in. They
come before anything specific to the task, so two workers of one role send the
same system text up to the task and share a provider prompt-cache prefix. They
are guidance only; a worker's tools, capabilities and approvals come from its
policy, never from this text.

The task description is sent as the worker's user message. This means context
should contain concise, relevant facts—not a full transcript. If the parent
needs to provide a large artifact, prefer a path and ask an explorer or
researcher to read it.

Workers use the parent's transport and the resolved model, and receive the
session's provider options such as temperature, top-p, completion limit, and
request options. They call `AgentRunnerBase.run()` directly, so the pool
explicitly wraps that path with the same snapshot/rollback transport retry
helper used by the main turn runner. Nullable provider usage fields are
normalized before Lauren's token arithmetic. Each worker gets its own
usage-ledger run ID under the parent run when accounting is enabled; its record
names the provider and model actually routed to that worker.

The parent receives only one aggregate tool result. Individual worker message
histories are not appended to the parent prompt. This keeps parent context
growth proportional to the bounded digest rather than to every worker turn.

## Parent, child, and peer communication

Each pool owns an `AgentMessageBroker` with authenticated mailboxes. The
available control-plane operations are:

| Operation | Direction | Purpose |
|---|---|---|
| `send_parent_message` | child → main | Send a bounded finding/status/handoff |
| `ask_parent` | child → main | Ask for a missing decision or requirement |
| `answer_subagent` | main → child | Resolve a correlated child question |
| `send_subagent_message` | main → child | Send a bounded instruction at a safe turn boundary |
| `poll_agent_messages` | child | Read ordered parent/peer mail |
| `send_peer_message` | child → child | Send to a worker of the same pool, or of a related pool by `<pool_id>/<worker_id>` |
| `list_reachable_workers` | child | List the running workers it may message, with their addresses |
| `ask_peer` / `answer_peer` | child ↔ child | Correlated clarification within the same pool |
| `collect_subagent_results` | main → pool | Read a running pool's snapshot or a finished pool's results |
| `list_subagent_pools` | main | List this conversation's pools with status and worker counts |
| `stop_subagents` | main → pool | Stop one worker (abort) or a whole pool (drain) |
| `retry_subagent` | main → pool | Re-run one failed or cancelled worker of a finished pool |
| `continue_subagent` | main → pool | Give a finished worker a follow-up; it resumes its own conversation |

Parent-directed status updates reach the foreground agent as untrusted worker
data. A foreground spawn includes them in its tool result. A background pool
can deliver an update at the next safe tool boundary or wake an idle direct
session. `collect_subagent_results` also includes the pool's updates.

The clarification flow is deliberately non-reentrant:

```text
child ask_parent
  → durable question + pending pool result
  → spawn_subagents returns awaiting_clarification
  → main calls answer_subagent(pool_id, question_id, answer)
  → same child memory resumes
  → main calls collect_subagent_results(pool_id)
```

The parent provider is never invoked recursively while its tool call is on the
stack. Messages are untrusted context and cannot switch modes, approve tools,
change workspace scope, or reach a pool that is not related to the sender's (see
[Messaging across pools](#messaging-across-pools)). Pending questions
have deadlines and explicit cancelled, expired, or orphaned outcomes. Parent and
peer messages are acknowledged only after the receiving worker completes a
provider turn successfully. A worker's outstanding message count is captured
when it finishes; a failed or cancelled turn does not acknowledge mail it did
not successfully consume.

### When a worker reads its mail

Mail reaches a worker at three moments: at the start of each provider run;
between two of its tool calls, after the tool results are committed and before
the model's next request; and whenever its model calls `poll_agent_messages`.
So a parent's `send_subagent_message` no longer waits for the worker's next
provider run. It reaches a worker that is partway through a long plan as soon as
that worker finishes its current tool call.

- **A tool call is never interrupted to deliver mail.** A worker inside a ten
  minute command reads the message when the command returns. To end work sooner,
  use `stop_subagents`.
- Mail delivered between tool calls is framed as untrusted context, like all
  worker mail, and shows in the worker's transcript as `message_delivered`; it
  is acknowledged (`message_acknowledged`) once the run that carried it
  succeeds.
- A transport retry rolls the worker's memory back to the start of the attempt;
  mail delivered during the failed attempt is delivered again in the retry.
- A message the model fetched itself with `poll_agent_messages` is not delivered
  a second time.

### Messaging across pools

A worker can write to a worker of another pool, so two pools running side by side,
or a worker and the pool it started, no longer have to coordinate through the
parent. A worker is addressed `<pool_id>/<worker_id>`; a bare worker id still means
"in my pool". `list_reachable_workers` lists the running workers a worker may
write to, nearest first, each with the `address` to use and its `relation`:

| Relation | The recipient's pool is |
|---|---|
| `same_pool` | the sender's own |
| `sibling_pool` | started by the same worker, or another top-level pool |
| `descendant_pool` | started by a worker of the sender's pool, directly or not |
| `ancestor_pool` | one that started the sender's pool, directly or not |

Pools of another conversation or another workflow phase, and pools in a different
tree, are never reachable. A refused message says which rule refused it:
`unknown_pool`, `unrelated_pool`, `recipient_finished`, `unknown_worker`,
`rate_limited` (at most 32 messages from one worker to another), or the
recipient's own `mailbox is full`.

- The message is delivered into the **recipient's** pool, which applies its own
  limits, and it reaches the recipient between its tool calls like any other mail.
  The recipient's transcript shows `mail from <pool_id>/<worker_id>: …`.
- **Ask across pools with a message.** Send with `requires_response=true`; the
  recipient replies with `send_peer_message(..., reply_to=<message_id>)`, and the
  reply reaches the sender's mail the same way. `ask_peer` stays within one pool:
  its question waits in the recipient's broker, which a worker in another pool
  does not watch.
- **Messages never carry authority.** They are untrusted context. Controlling a
  pool (`collect_subagent_results`, `stop_subagents`, `retry_subagent`) is still
  limited to the agent that started it.
- A worker that started a pool is the `main` of that pool, and reads its updates
  with `collect_subagent_results`; a worker of an ancestor pool can address it
  directly by `<pool_id>/<worker_id>`.

## Concurrency and failure semantics

`max_concurrent` controls an asyncio semaphore and defaults to the configured
`subagents.max_concurrent` (four by default). The tool rejects a requested
concurrency above that ceiling and never starts more than the effective limit
at once. The number of task entries is separately bounded by
`subagents.max_workers` (32 by default). Results are collected in the original
task order even if workers finish in a different order.

**Subagents have no limits.** A worker may use as many turns, tool calls, model
calls, tokens, minutes and dollars as its task needs, and a pool has no
aggregate ceiling on any of them: no turn limit, no tool-call or iteration
budget, no total-time budget and no cost budget. Each worker may write as much
in one reply as the main agent (`[execution] max_output_tokens`, not
lauren-ai's 4,096-token default). The only bounds left are structural:
`max_workers`, `max_concurrent`, `max_tasks`, `max_active_pools` and
`max_depth`. Stopping a pool is
something a person or the parent does on purpose (`stop_subagents`, or the
panel), never something the runtime does for you because a counter ran out.

The settings that used to cap a pool — `subagents.max_tool_calls`,
`subagents.max_iterations`, `subagents.max_total_time_s`,
`subagents.max_tokens`, `subagents.max_budget` and
`subagents.on_budget_exceeded` — were removed. A configuration that still sets
one is refused at load and names the key, and `spawn_subagents` no longer takes
a `budget` argument or a type a `max_turns`.

```toml
[subagents]
max_workers = 32
max_concurrent = 4
stop_grace_s = 5.0
```

### Pool usage

Usage is counted and reported, never limited. A worker's provider calls are
recorded in the session usage ledger under a run id that names its pool
(`<parent run>:<pool id>:subagent:<task id>`), so a pool's usage is the sum of
its workers' completed ledger records — the same records the session total is
built from, never a second meter. The tool result and the
`SubagentPoolCompleted` kernel event carry:

- `usage`: `input_tokens`, `output_tokens`, `cache_read_tokens`,
  `cache_write_tokens`, `total_tokens` (input plus output), `calls`,
  `cost_usd` and `cost_status`. Cost is summed only over calls with a known
  cost; if any call's cost is unknown, `cost_status` is `unavailable` and
  `cost_usd` is `null`, never `0`.

It holds counts only, never prompt or result text. The panel shows the same
figures (see [The subagent panel](#the-subagent-panel)).

A worker has no wall-clock deadline. `spawn_subagents` takes no `timeout_s`, a
role has no `max_turn_time_s`, and nothing marks a worker "stuck" because it has
run for a long time: a worker that is still working is shown as running, however
long that has been. It ends when it finishes, fails, or is stopped on purpose
(`stop_subagents`, the panel, or `agenthicc agents stop-worker`). A failed worker
is a failed result, not a pool exception, and its siblings continue.

Worker exceptions are converted into `SubagentResult(ok=False, error=...)`.
The pool normally returns an aggregate even when some workers failed. The
outer tool sets `ok` to `false` whenever any worker failed:

```json
{
  "ok": false,
  "pool_id": "…",
  "total": 3,
  "succeeded": 2,
  "failed": 1,
  "error": "1 subagent(s) failed",
  "results": "=== explorer #1 … ===\n…\n\n=== tester #1 (✗ failed …) ===\n…"
}
```

This is intentionally a recoverable tool result. The parent can retry only
the failed task, use a direct tool, or explain the limitation. A failed pool
does not get stored as a successful resume result.

Worker stops use explicit, idempotent `abort` or `drain` requests. `abort`
cancels a running worker immediately and preserves text from its last completed
provider turn as a partial result. `subagents.stop_grace_s` bounds how long the
pool waits for cancellation cleanup; an overrun is recorded as a cleanup error.
`drain` lets running workers finish and prevents queued workers from starting.
Not-started workers are named in the aggregate but excluded from its `total`
and `failed` counts. Parent cancellation requests an abort for the pool, waits
for worker cleanup, then propagates cancellation.

After the pool finishes, `r` on a failed or cancelled worker starts a fresh
attempt for that worker only. Successful siblings are not rerun, and prior
attempt results remain in lifecycle history and the worker transcript. The
retry uses the same task and inherited runtime policy; it starts with a fresh
communication broker because the prior pool's peers are no longer running.

## Depth and fan-out governance

The top-level pool is depth 1. `subagents.max_depth` defaults to `1`, preserving
the current flat behavior: built-in roles do not declare `spawn_subagents`, and
the worker withholds the tool at the limit even if a role explicitly allows it.
To opt a custom type into bounded nesting, raise `max_depth` and add
`spawn_subagents` to that type's `allowed_tools`. The direct pool constructor
also refuses any child depth above the configured maximum, so tool visibility is
not the only guard. Refusals include current depth, limit, `Remaining nesting
levels: 0`, and the setting to change.

Every worker is also told where it stands. Its system prompt ends the role and
policy text with a `NESTING DEPTH` section: its depth of the most `max_depth`
allows, the nesting levels it has left (`max_depth − depth`), and whether
`spawn_subagents` is actually available to it. A worker with levels left and the
tool is told what a pool it starts will have (depth + 1, one level fewer); a
worker at the limit is told it cannot start subagents; a worker whose role or
mode withholds the tool is told so even when levels remain. The notice is
advisory text: tool visibility and the pool's own depth check still enforce the
limit.

The default fan-out settings are finite:

| Setting | Default | Enforcement |
|---|---:|---|
| `subagents.max_tasks` | 64 | Rejects an oversized task list before constructing workers |
| `subagents.max_concurrent` | 16 | Hard ceiling; the tool's omitted argument still requests 4 |
| `subagents.max_active_pools` | 16 | Process-wide limit on pools admitted at once |
| `subagents.max_depth` | 1 | Worker delegation is withheld at the cap |

`[subagents.depth_limits."N"]` can override `max_tasks` and
`max_concurrent` independently for a depth. A depth with no value inherits that
ceiling from its nearest configured ancestor, or from the top-level setting.
The model may request lower concurrency. A request above the ceiling, or below
1, is refused before any worker starts — no value is clamped in either
direction. The refusal names the ceiling and its configured source
(`max_concurrent_limit`, `max_concurrent_limit_source`) and echoes the refused
value as `max_concurrent_requested`; it carries no `max_concurrent_used`,
because nothing was used. An accepted request reports `max_concurrent` and
`max_concurrent_used`. Task-count refusals report the configured source as well. Pool-count
refusals name the pools already running. A refused pool is not recorded as
started in the durable journal.

A pool carries a bounded ancestry of `(type, task)` signatures. If a child
repeats one of its ancestor's tasks, admission is refused with the full bounded
chain rather than letting the nesting recurse. `WorkerState` and `SubagentPoolState`
carry depth and parent-pool identity; nested panel summaries show the depth,
while depth-1 summaries remain unchanged.

Depth tiers can further narrow a role without changing its definition:

```toml
[subagents.depth_tiers."2".reviewer]
allowed_tools = ["read_file", "search_files"]
allowed_models = ["model-id"]
```

A tier's tool set must stay within the type's declared tools and any earlier
tier. Model tiers require a finite ceiling from the type's fixed model or
`subagents.allowed_models`, and may only narrow that ceiling. Unknown types and
widening profiles are rejected when the spawn tool is constructed. These tables
are pool settings, not additional Markdown agent-definition keys.

## Why a worker can appear to return only `read_file`

The transcript in the incident report is explained by this sequence:

1. The parent asks a `documenter` worker to rewrite a chapter and return the
   full content.
2. The worker receives a fresh conversation, not the parent's transcript. It
   calls `read_file` (and sometimes `list_directory`) to inspect its source.
3. The provider ends the worker turn with empty `content`. Tool results are
   present only in the worker's private memory; they are not automatically
   copied into the parent response.
4. Before this fix, `SubagentWorker.run()` converted that empty response into
   `Executed tool call(s): read_file.` and `_aggregate()` truncated every
   successful section to 2,000 characters. The parent consequently had neither
   the requested chapter nor a durable worker transcript.

The current contract addresses each step without sharing mutable histories:

- The role and generic final-response prompts tell the worker that the parent
  sees only final prose and that explicitly requested full content must be
  returned verbatim.
- An empty provider completion receives one bounded finalisation turn using
  the worker's existing private tool history. A provider failure on that
  recovery turn falls back to the explicit tool summary instead of hiding a
  successful tool invocation.
- The parent-facing aggregate preserves complete worker text. The
  2,000-character limit remains only on TUI/kernel diagnostic projections.
- Each worker result is fsync'd to `conversation-journal.jsonl` before its
  completion event, and a complete aggregate is fsync'd before
  `spawn_subagents` returns. The parent runner then commits the same aggregate
  as the normal tool result in its shared provider memory.

If the worker still returns only a tool summary after this contract, the
provider did not produce the requested artefact even after the recovery turn;
that is a model/task failure, not a persistence failure. The durable journal
still contains the exact worker result and diagnostics for inspection.

Filesystem writes have a separate rule: when `write_file` is present in both
the parent-visible tool list and the role allow-list, the child invokes the
same session filesystem tool and its write is immediately visible in the
workspace (subject to mode approval and workspace authorization). A
`documenter` task that only calls `read_file` has not written a chapter; it
must either call `write_file`/`patch_file` or return the complete content for
the parent to apply. Worker provider messages are isolated, but filesystem
side effects are not rolled back merely because the worker's prose is short.

## Resume and cache behaviour

Before creating a pool, the tool scans the durable `ConversationJournal` when
available, then the restored `ConversationStore`, for a recent complete
`subagent_pool_result` with the same fingerprint. The journal is authoritative
for restart recovery; the reactive store remains a compatibility path for
lightweight callers and already-restored TUI sessions. The fingerprint is an
order-insensitive hash of every task's type, task text, context, selected type
policy revision, and inherited parent policy revision:

```text
(agent_type, task_description, context, inherited_policy_revision, type_policy_revision)
```

It also includes each referenced type's effective routing policy: provider,
model, effort, context budget and model window, parent model, operator defaults,
allowlist, call-override setting, and permission constraints. Task order does not
matter; changing task text, role, context, inherited policy, routing, or a type's
permissions invalidates the cached result. The policy inclusion prevents a result
created under weaker mode or permission constraints from being replayed after a
policy change.

Only a pool with `failed == 0` is cached. Partial results are deliberately not
treated as successful cache entries. A cached call returns `pool_id: "cached"`,
does not call the provider, and appends a small “Resumed” system event for the
TUI. Every worker result—including failed and timed-out results—is retained in
the journal for diagnostics. The system does not replay five completed workers
and rerun only three from an interrupted eight-worker pool; a later, new parent
turn that requests the same tasks starts a new pool as a whole.

A separate lifecycle receipt covers replay of the *same logical parent run*.
The pool start and task fingerprint are journaled before workers can perform
side effects. Replaying that tool call returns its exact durable background
receipt, its terminal aggregate, or an `in_progress` response; it never starts
a duplicate pool. If the process crashes, resume marks unfinished workers
`interrupted` and preserves results already written. It does not automatically
rerun interrupted work. A graceful session shutdown records `cancelled` instead.

An interrupted background or phase-owned pool is announced once, as one notice
for the pool rather than one per worker. The notice names the workers that
finished and those that did not, says that nothing was run again, and points to
`collect_subagent_results` for the finished results. Whether to spawn the
unfinished tasks again is the agent's decision: a worker that did not finish may
have left partial changes. See
[Subagent pools a restart interrupted](workflows.md#subagent-pools-a-restart-interrupted).

### Background pools

In a direct terminal turn, `spawn_subagents` returns a durable `running` receipt
after the pool starts. The agent can keep working or finish its reply while
workers run under the session's task supervisor. The receipt includes a
`pool_id` and each worker's ID and label. Every worker that finishes sends the
agent its own notice, so the agent can read that worker's result without waiting
for the rest of the pool. `collect_subagent_results` on a running pool returns
the finished workers' results under `finished`; a pool is complete when the
final worker's notice says so, and only a terminal collection counts toward a
phase's gate.

A worker's notice reaches the agent at its next tool boundary if a turn is
active. If the session is idle, the notice starts an automatic turn, and
workers that finish together share it. A queued user
message takes priority and the next turn receives the notice with it. The
journal records each completion and its delivery, so a dropped wake can be
recovered. Reopening a session leaves saved notices for the first user turn.

The status line shows running pools and completions awaiting delivery. The
panel shows how long each live pool has gone without a worker event. Completion
and question notices appear as automated events in the live view and
transcript. Esc during an automatic turn pauses further wakes until the next
user submission. Starting or interrupting a wake preserves the draft.
`/usage` reports automatic-turn costs separately and `/perf` counts recovered
wakes.

The notice contains the pool ID, status and worker counts. Worker output
reaches the model in the result of `collect_subagent_results(pool_id)`. Approval
requests surface in the main session with the worker's name.

### Background pools in a background session

A [background session](background-sessions.md) (`--detach`, `/background`,
`agents resume`, a schedule, `/loop`) runs its pools in the background too, with
no terminal attached. When its agent ends its turn while a pool it started still
runs, the worker does not finish: it stays `running`, shows the activity
`Idle, waiting for subagent pool 1a2b3c4d (2 workers)` (in `agents list`, the hub
and `agents status`), and wakes the agent with the same notice the terminal
session sends when a worker finishes. The agent then calls
`collect_subagent_results` and the worker goes idle again, or finishes when
nothing is left. One hold covers pools and terminals together (a pool and a
command can hold the session at once), so there is one set of bounds:

- `[background] idle_hold_max_s` (default 3600 s, 1 to 604800): the longest the
  session waits, idle, for the next pool or terminal to finish.
- `[background] idle_hold_max_wakes` (default 50): the most wake turns.
- The session's `wall_timeout_s`, when set, ends the hold too.

When a bound runs out the session cancels the pools that still run, leaves a note
in the conversation (naming the pool and why, and pointing at
`collect_subagent_results` for what finished before the stop), and finishes
`completed` with the exit reason `idle_hold_expired`. Cancelling or deleting the
session ends the hold at once and cancels the pools without waking the agent.
A pool never outlives the session that started it. Set
`[background] idle_hold_enabled = false`, or `subagents.spawn_mode = "foreground"`,
to have `spawn_subagents` block the turn in a background session as it did before
(the prompt and the tool description then say so). A background session applies
your `[subagents]` settings like the terminal session does, and a worker's
`ask_parent` follows `on_clarification`, which defaults to `fail` there. See
[Background sessions](background-sessions.md#a-background-session-waits-for-its-terminals-and-pools).

### Workflow phase pools

When the operator detaches a hosted terminal, active workers keep their
original task IDs, attempt counters, communication routes and deadlines.
Reattaching restores the live view of the same pools. The phase still
collects the results before it advances. See
[Background sessions](background-sessions.md#detach-and-reattach-a-live-session).

The same is true of an ordinary session with no workflow: `/bg`, `/background`
and `/detach` never cancel a live worker, and each worker that finishes
notifies the parent agent, with the terminal attached or not.
In a terminal-owned session the command is refused with `runtime_not_hosted`
instead, because cancelling the turn would abort the pools. The agents hub
transcript shows the pool, each worker's result, any stop request and the
notice the parent received, under the role `subagents`.

Interactive phases using the declarative runner or the shared CodePlan phase
turn can continue after admission. The phase needs journal-backed memory,
collection access, and either permission to answer worker questions or the
`fail` clarification setting. When the phase yields, the status line shows
that it is waiting. A worker update, question, or completion resumes the same
phase. Progress updates carry bounded worker data and results come through
collection. Each terminal collection must commit before a later batch can
advance the phase.

Esc pauses the phase while admitted background workers continue. Nothing is
sent to the model while it is paused, and messages you send are held. When the
last of those workers finishes, the run resumes by itself, through the same
guarded path as `/workflow resume`: the phase receives the finished notice,
collects, and then takes your held messages in order. The pause row says so
(`… paused at Generate. It resumes when its subagents finish; /workflow resume
continues it now.`) and the resume row ends `after its subagents finished`.

Only that case resumes on its own. A run you pause when no pool is still
running (including one whose pool has finished but is not yet collected) stays
paused until you resume it, and so does a run stopped with Ctrl+C or paused by
a failure, a timeout or a restart: a failed run is never retried unattended.
If the automatic resume is refused (for example its provider profile is no
longer valid), the run stays paused, says why, and is not tried again.

Reset or abandon settles the phase's live pools before releasing it. Session
handoff requires collection first.

### Foreground pools

Set `subagents.spawn_mode = "foreground"` to have the spawn wait for its
aggregate. `--headless` runs (attached to a caller's stdin and stdout, with no session
record to show or end a wait), a background session with `idle_hold_enabled = false`,
and phases without a supervised delivery path also wait. In the terminal, Ctrl+B detaches an active foreground
pool when its turn supports delivery and returns a `backgrounded` receipt. The
same key moves a running foreground shell command to a terminal (see
[Command execution](command-execution.md#moving-a-running-command-to-the-background));
with both running, one press moves both. Esc cancels a foreground pool.

### Worker questions

A background worker's `ask_parent` follows `subagents.on_clarification`.
`queue` keeps the question open and sends a notice through the same delivery
paths as completion. The parent reads the question via
`collect_subagent_results` and resumes the worker with `answer_subagent`.
`fail` ends the wait immediately and asks the worker to state its assumptions.
The default is `queue` in the terminal and `fail` in other runners.

### Controlling pools from the model

- A bounded `collect_subagent_results(wait=True)` ends early when a user
  message or notice is waiting. Check `interrupted` in the running snapshot.
- `list_subagent_pools()` lists the pools of this conversation: live handles
  and, for the root conversation, every pool folded from the journal (including
  pools from earlier turns), each with `status`, `background`, `total`,
  `succeeded` and `failed`.
- `stop_subagents(pool_id, worker_id=None, mode=None, reason="")` stops one
  worker (default mode `abort`) or the whole pool (default `drain`). The stop
  is recorded with source `parent_model`; repeating it returns the same
  request id. A pool drain also returns `not_started`, the workers that were
  still pending and will never start. A finished pool answers `the pool is not
  running`.
- `retry_subagent(pool_id, worker_id)` re-runs a failed or cancelled worker of
  a finished pool as a new attempt with the original type, model, policy,
  pool scope and depth. It refuses a pool still running, a retry that would exceed
  `subagents.max_active_pools` (a retry reactivates its pool), a worker that
  succeeded or never started, an unknown worker, and a retry whose worktree
  cannot be made, each with its reason.

- `continue_subagent(pool_id, worker_id, message)` gives a finished worker a
  follow-up. Where a retry starts over from the task text, a continuation
  resumes the worker's own conversation: everything it read, ran and said, with
  `message` as its next instruction. Use it to send a reviewer's findings back to
  the implementer that wrote the code instead of spawning a worker that must
  rediscover it. It works after success, failure or a stop, once the pool has
  finished, and waits for the attempt to end like `retry_subagent` does.

  A continuation is a new attempt of the same worker, built by the same
  constructor as a retry, so it keeps the pool's model, depth, event sinks and
  usage run. It counts: the attempt number rises, the worker's `turns` add up
  across its life (a worker has no turn limit, but any limit would see every
  turn), its spend lands in the same ledger run, and the panel and the worker
  transcript show it (`attempt N: continues its conversation`, then the
  follow-up as the attempt's prompt). Its evidence is its own: a mutating role
  that only talks in a continuation fails with `missing_mutation`, like any
  attempt. Its policy is the pool's, narrowed by the policy of the agent that
  continues it, so a parent that has since lost a capability (for instance by
  switching to Plan) does not hand it to its worker, and one that gained a
  capability does not widen it. A worker that ran in a git worktree
  is continued in a new worktree cut from the parent's current state, as a
  retry is (SUBAGENT-24), and its changes are applied back the same way; one
  that shared the workspace keeps sharing it.

  It refuses, with an `error_code` and a reason, a pool still running
  (`pool_running`), an unknown worker (`unknown_worker`), a worker not yet
  finished (`worker_not_finished`), a pinned workflow worker
  (`workflow_worker`), a worker that never ran and so has no conversation
  (`no_history`), and a continuation that would exceed `subagents.max_active_pools`
  (`active_pool_limit`). How long a worker stays continuable is the
  finished-pool handle limit below: a worker's conversation lives in the
  session's memory, trimmed to the worker's context window, so a pool that has
  been dropped from the 32 most recent finished pools, or that was finished
  before a restart, answers `pool_not_held` and says so. Spawn a new worker and
  give it the context it needs.

Retryability does not depend on which pool the TUI panel shows: the
conversation registry keeps every live pool and the 32 most recent finished
ones. A nested worker's control tools see only the pools it spawned itself
(its ownership lineage), never its parent's or siblings' pools.

### Collecting a pool

`collect_subagent_results(pool_id, wait=False, timeout_s=None)` reads a pool
without blocking unless asked to wait:

- A running pool returns `status: "running"`, one row per worker (`worker_id`,
  `label`, `type`, `status`, `attempt`, `elapsed_s`) and any question a worker
  is waiting on (`pending_questions`).
- `wait=true` waits up to `timeout_s` seconds, capped by
  `subagents.collect_wait_max_s` (default 60, at most 3600). A pool still
  running then returns the snapshot with `timed_out: true`; it never raises.
- A finished pool returns its results — `status` (`completed`),
  counts, `results`, `values`, `usage` — identically on every call.
- A pool with no live handle — finished in an earlier turn, or left by a
  process that restarted — is read from this conversation's journal, including
  `interrupted` pools with their preserved worker output. A pool id from
  another conversation is refused.

The worker text therefore reaches the parent only as the output of a tool it
called, as it does for a foreground pool.

## TUI and kernel observability

### The subagent panel

While a pool runs, the live block shows a distinct subagent panel below the
composer's bordered input area and above the footer (AGX-08). The summary is
derived from the current immutable pool snapshot; zero categories are omitted,
approvals are distinct from queued work, and the concurrency limit appears only
when it explains queued workers:

```text
  Subagents · 1 needs input · 1 running · 1 queued · 1/4 done · limit 2 · 5.6k tok · ~$0.071  Ctrl+O details
  ● Explorer 1  Read src/agenthicc/background/store.py        0:42  3.1k  ~$0.039
  ◆ Executor 1  Needs approval: run tests/unit/test_store.py   1:05  1.8k  ~$0.021
  ✓ Reviewer 1  3 findings in the scheduler                    0:31  0.7k  cost unknown
```

**Token and cost total.** The summary ends with the pool's tokens (input plus
output) and cost, and each worker row ends with that worker's, when the terminal
is 120 columns or wider. Both come from the session usage ledger, the figures the
pool's tool result reports under `usage`, so the panel and the report cannot
disagree. They count completed provider calls only, so a figure rises when a
call finishes, never while one streams, and a worker's figure includes every
attempt. Cost carries its provenance: `$0.039` is reported by the provider,
`~$0.039` is estimated from a price table, and `cost unknown` means at least one
completed call has no cost, so the known part is not presented as the total.
An unknown cost is never shown as `$0`. A pool or
worker with no completed call, and a session without a usage ledger, show
neither tokens nor cost. When the summary does not fit, the cost goes first,
then the tokens, before any failure or approval count. Earlier pools in the
focused panel (`Ctrl+O`) show their total on their header, and a worker's
transcript header shows that worker's.

A worker whose provider request is being retried says so on its own row
(`Rate limited (HTTP 429) · attempt 1 of 2`) until its next tool call or
message; a worker's retries never add rows to the parent's transcript
([Retries](tui.md#retries)).

Each row has one normalized worker identity and a readable activity. At 64
columns and wider, elapsed time and compact token counts are shown when they fit;
otherwise metrics yield before identity and activity. At 40–63 columns, rows keep
status, identity and an activity prefix but omit metrics. Below 40 columns, the
summary and one selected/attention row remain; a terminal shorter than 24 rows
shows the summary alone. `Ctrl+O` or `/subagents` still exposes every worker,
full task, exact elapsed time and exact token count. Past six rows the live list
collapses the rest into `… +N more`.

Status is not conveyed by color alone. Screen-reader rows use plain sentences
such as `waiting for approval, Executor 1, Needs approval: run tests`; queued,
failed and stopped states are also spoken explicitly. Finished rows stay 30
seconds and then fold into the summary; failed rows stay until dismissed.
Everything shown is redacted with the session-export redactor.

The scrollback start announcement prints one header and at most three task
previews; larger pools end with `+N more · Ctrl+O details`. The overlay remains
the source for full tasks. Completion reports successful progress and any
non-success count. The current completion event combines failed and stopped
workers in its `failed` aggregate, so scrollback honestly labels that aggregate
`unsuccessful (failed or stopped)` rather than inventing separate counts. The
active panel still distinguishes failed from stopped using each worker snapshot.

`ConversationStore.subagent_pool_state` holds an immutable `SubagentPoolState`
snapshot that the pool replaces on every change, so subscribers hear about each
one. A finished pool stays published (with `finished_at`) while the panel still
lists rows; the store's tick clears it afterwards.

### Focus, transcripts, stopping and backgrounding

Ctrl+O (or `/subagents`) moves focus from the prompt to the panel: ↑/↓ select
a worker — the session's earlier pools are listed below the current one —,
Enter opens its transcript and Esc returns to the prompt. Earlier pools come
from the conversation journal, with each pool's status (`completed`,
`cancelled`, `interrupted`) in its header, so a restored session
lists a pool a crash interrupted even when it left no transcripts; the
transcripts add each worker's activity. In a transcript, ←
and → move to its siblings, `f` follows new events, and Esc (or ↑ at the top)
returns to the conversation. The keys are the key map's `subagents` and
`transcript` contexts, so `~/.agenthicc/keybindings.toml` can rebind them. In
a session, the agents hub's Running tab also lists the turn's workers, and
Enter on one opens its transcript.

`x` aborts the selected worker, in the panel or its transcript. Only that
worker is cancelled: its completed provider-turn output is preserved as a
partial result, the other workers continue, and the parent receives the pool
aggregate. On a failed row, `x` dismisses it instead; after the pool finishes,
`r` retries a failed or cancelled row without rerunning its siblings.
`SubagentPool.request_stop()` and `SubagentPool.request_pool_stop()` expose the
idempotent lifecycle requests; `stop_worker(worker_id)` remains the panel's
abort shorthand, and `active_pool(pool_id)` finds a running pool.

Ctrl+B in the composer backgrounds the active pool and immediately returns a
durable receipt to the parent. The pool remains owned by the session and is
cancelled when that session shuts down. Its terminal result is delivered to the
provider conversation as a synthetic user message at the next logical-turn
boundary, never inside a provider loop already in progress.

Each worker's transcript is
`~/.agenthicc/sessions/<session-id>/subagents/<pool-id>/<worker-id>.jsonl`,
with the pool's workers in `pool.json` beside them: the task, the agent's
messages, each tool call's start and result, approval requests and decisions,
and the final result, one JSON line each and redacted. A background thread
writes them in order; a transcript is kept under 2 MiB by dropping its oldest
events behind a `truncated` marker, and it is deleted with the session. The
parent agent never reads them, so its provider requests are byte-identical
with and without them.

### Approvals name the worker

A worker's approval prompt says who asks — `executor #1 (executor) wants to
run bash` — and `o` opens that worker's transcript before you decide; closing
it returns to the prompt. Esc denies that single call without stopping the
worker. `ApprovalRequest.requester` carries an `ApprovalRequester` (label,
role, pool and worker IDs); a background session records it in the inbox item,
so the agents hub's request card shows it too.

### Events

Every subagent emission is one `SubagentEvent`
(`agenthicc.subagents.events`), and each sink records a projection of it: the
kernel event, the conversation-store scroll event, the worker transcript line
and the panel row. `LIFECYCLE_TABLE` is the normative map; no sink records a
state the table does not name:

| Transition (`event`) | Kernel event | Scroll kind | Transcript kind | Panel status |
|---|---|---|---|---|
| `pool_opened` | `SubagentPoolStarted` | `subagent_pool_started` | — (`pool.json`) | — |
| `worker_scheduled` (a retry) | — | — | `attempt_started` | pending |
| `worker_started` | `SubagentStarted` | — | `prompt` | running |
| `worker_text` | — | — | `text` | running |
| `tool_started` / `tool_finished` | — | — | `tool_started` / `tool_finished` | running |
| `approval_requested` | — | — | `approval_requested` | waiting |
| `approval_resolved` | — | — | `approval_resolved` | running |
| `stop_requested` | — | `subagent_worker_stop_requested` | `stop_requested` | — |
| `message_delivered` | — | — | `message_delivered` | — |
| `message_acknowledged` | — | — | `message_acknowledged` | — |
| `hook_decided` (a start or stop hook; see [Start and stop hooks](#start-and-stop-hooks)) | `SubagentHookDecided` | — | `hook_decided` | — |
| `worker_finished` | `SubagentCompleted` | `subagent_worker_done` | `finished` | done |
| `worker_failed` | `SubagentFailed` | `subagent_worker_failed` | `finished` | failed, stopped |
| `pool_finished` | `SubagentPoolCompleted` | `subagent_pool_done` | — (`pool.json`) | — |
| `transcript_degraded` | — | `subagent_transcript_degraded` | — | — |

A transcript's `truncated` line marks the file itself, not a transition.

Every kernel and scroll payload carries the same envelope: `schema_version`
(1), `event_id`, `at`, `event`, `pool_id`, and — on every worker-scoped event —
`worker_id` and `attempt`, plus `session_id` and `run_id` (the worker's ledger
run id) when the pool has them. Kernel events also carry `schema_version` on
the event itself, declared once in `agenthicc.kernel.events.EVENT_SCHEMA_VERSIONS`.
Transcript lines carry `schema_version`, `pool_id` and `worker_id`, so a copied
`.jsonl` file is still attributable. A success and a failure are distinct kinds
(`subagent_worker_done`, `subagent_worker_failed`) whose payloads differ only in
`event` and `ok`.

The pool drains the processor before returning the aggregate, so every emitted
pool and worker event has been processed and handed to the event log before the
parent receives the tool result. `subagent_pool_result` stores the complete
aggregate in the reactive turn and durable journal, but has no verbose renderer
because the parent tool result is the user-facing artefact.

#### Redaction and bounds

Every text field passes through the session-export redactor before it is cut
to its display bound: the worker's answer (`text`), its `error`, and the
parent's task text (`task` in `SubagentStarted` and in each
`subagent_pool_started` worker row). Redaction runs on the complete text, so a
secret that straddles the bound is masked whole, and it is idempotent, so text
the pool redacted is unchanged when the transcript writer redacts it again. A
cut value says so: the main text carries `truncated: true` and its untruncated
`text_length`, and any other field carries `<field>_truncated` and
`<field>_length`. A value that fit carries neither.

| Field | Bound (characters) |
|---|---:|
| worker answer (`text`) | 2,000 |
| `error` | 1,000 |
| task text (`task`) | 2,000 |
| pool aggregate (`SubagentPoolCompleted.text`) | 16,000 |
| transcript text (`prompt`, `text`, `finished`) | 4,000 |

| Representation | Where | Size policy |
|---|---|---|
| Complete result | `spawn_subagents` / `collect_subagent_results` tool result | unbounded, redacted structured values |
| Complete journal record | `subagent_worker_result` and pool lifecycle records | unbounded, durable |
| Bounded preview | kernel and scroll payloads, transcript lines, panel activity | redacted, then cut, with markers |

#### Diagnosing a pool

`SubagentPoolState.diagnostics(now)` derives, from fields that already exist and
with no new meter: each worker's `elapsed_s`, the pool's `wall_clock_s` (how
long it has run — a measurement, not a limit), `success_rate_by_type` and
`transcript_write_failures`. `transcript_write_failures` also appears on
`SubagentPoolCompleted` and `subagent_pool_done`.

A transcript write that fails (a full disk, for example) does not fail the
worker, but it is counted, and the pool emits one `subagent_transcript_degraded`
scroll event so a partial transcript is labelled partial.

`agenthicc.subagents.replay.replay_pool(pool_id, journal=..., transcripts_root=...)`
merges a pool's transcripts with its journal records into one ordered
timeline. Its fidelity, stated as `REPLAY_FIDELITY`: kernel subagent events are
projection-only and never stored, so they cannot contribute, and the timeline
replays what happened without re-deriving pool state. `partial` is true when a
transcript was compacted.

## Start and stop hooks

A user can put a rule between a worker and its report. Two lifecycle hooks run
on every attempt of every worker: **start** (before the first provider turn; it
may add context) and **stop** (when the worker is about to complete; it allows,
allows with a note, or refuses once). The design is
SUBAGENT-34 (`prds/subagents-nov/`).
`docs/guides/hooks.md` explains why this is not a tool hook.

A hook is a `SubagentHook` exported from an extension file, next to
`SUBAGENT_TYPES`:

```python
# .agenthicc/tools/gates.py  (or ~/.agenthicc/tools/gates.py)
import asyncio
from agenthicc.subagents import StartDecision, StopDecision, SubagentHook


class TestsMustPass(SubagentHook):
    name = "tests-must-pass"
    agent_types = ("implementer",)   # fnmatch on the role; () = every worker
    timeout_s = 120                  # per call; default 30, at most 600

    async def on_subagent_start(self, ctx):
        return StartDecision.add_context("Run `uv run pytest tests/unit -q` before you finish.")

    async def on_subagent_stop(self, ctx):
        if not ctx.evidence.has_success_evidence:
            return StopDecision.allow()          # nothing changed: nothing to test
        proc = await asyncio.create_subprocess_exec(
            "uv", "run", "pytest", "tests/unit", "-q", "-x",
            cwd=ctx.workspace,                   # the worker's own worktree, if it has one
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        if proc.returncode != 0:
            return StopDecision.refuse("pytest fails:\n" + out.decode()[-1500:])
        return StopDecision.note("unit tests pass")


SUBAGENT_HOOKS = [TestsMustPass()]
```

### What a hook may do

| Call | Decision | Effect |
|---|---|---|
| start | `StartDecision.proceed()` | Nothing. |
| start | `StartDecision.add_context(text)` | `text` (at most 4,000 characters per hook, 8,000 in all) is appended to the attempt's first message inside a block that says it was written by the operator's hook, not by the parent. |
| stop | `StopDecision.allow()` | The worker completes. |
| stop | `StopDecision.note(text)` | The worker completes; `text` appears in the parent's evidence footer (`hooks tests-must-pass: unit tests pass`), not in the worker's text. |
| stop | `StopDecision.refuse(reason)` | The worker is sent back for **one** extra run on its own conversation. |

The stop hook is called with `ctx.evidence`, a `StopEvidence`: the tools the
worker called, the paths it changed (git's list, in a worktree), the calls the
runtime refused, its turns so far, how many mutating and executing calls
succeeded, its role's `completion_evidence` rule, whether that rule is met, and
whether the extra run was already used. It never contains what the worker said:
success is what the runtime observed, not what the model claims.

### The extra run is visible, counted, bounded and recorded

- **Visible.** The refusal is a `hook_decided` line in the worker's transcript
  (and its overlay), with the hook's name and the reason, and the extra run
  starts from a message marked as written by the operator's hook.
- **Counted.** The extra run's provider turns are added to the worker's `turns`
  (the figure the evidence footer, the journal and a future limit use), and to
  the usage ledger, like any other turn.
- **Bounded.** One extra run per attempt. After it every stop hook runs once
  more; a second refusal is recorded as `refuse_not_honoured`, noted in the
  footer, and the worker completes with its runtime-observed outcome. A hook can
  never loop a worker.
- **Recorded.** A `SubagentHookDecided` kernel projection event and the
  transcript line, so `replay_pool` shows the same thing.

The runtime still adds no turn of its own: a mutating worker that only talks
fails `missing_mutation`, and only a hook you wrote can ask for another run.

### When a hook misbehaves

A call that raises, runs past its `timeout_s` or returns the wrong type is
reported with a named reason (`hook_error`, `hook_timeout`, `hook_malformed`),
in the transcript and the kernel event. By default the hook **fails open**: a
start hook adds no context, and a stop hook allows, with a footer note that the
completion was not checked. Set `fail_closed = True` on a hook that is a gate:
the worker then fails with `error_code` `start_hook_failed` or
`stop_hook_failed`, naming the hook and the reason, and keeps its partial text.
A stop request or parent cancellation always ends a hook call. Nothing waits
for a hung hook beyond its timeout.

### Scope, trust and policy

- **Which workers.** Every worker: any role, nested workers, workers started by
  a workflow phase, and in foreground, background, headless and detached
  sessions, because they all use the session's registry. The matcher is the
  `agent_types` patterns. Each attempt (first, retry, continuation) runs start
  and stop once; a pinned workflow worker (`workflow` task) takes the start
  context in its intent and runs stop hooks, but has no conversation to send
  back, so a refusal is recorded and noted, not honoured; use `retry_subagent`.
- **Order.** Registration order: user-global files, then project files, each
  directory in filename order. A hook with the same `name` as an earlier one
  replaces it (a project hook overrides a user one). Hooks run one at a time.
  The first refusal ends a stop pass; notes accumulate.
- **Trust.** Hooks load through the tool plugin loader, so a project file under
  `.agenthicc/tools/` is imported only after `agenthicc trust add <file>`, and
  an edit voids the record. Hooks run with your permissions, not inside the
  workspace sandbox, like any tool plugin.
- **Policy.** A hook is handed read-only data and returns text. It receives no
  policy, tool list or approval service. The context and the extra run are
  messages to the worker, which still runs under its own policy, tool surface
  and approvals: a refusal that says "write the file" does not unblock a
  worker whose mode blocks writes.
- **Switch.** `[subagents] hooks = false` removes every hook for the session.
- **Reload.** Hooks load at session start, as `SUBAGENT_TYPES` do.

## Custom roles and aggregators

Register a role with a fresh registry and pass that registry to the factory:

```python
from agenthicc.subagents import SubagentTypeRegistry, SubagentTypeSpec

registry = SubagentTypeRegistry()
registry.register(
    SubagentTypeSpec(
        name="api_reviewer",
        description="Reviews API changes for compatibility and security.",
        allowed_tools=frozenset({"read_file", "search_files", "grep_files"}),
        system_prompt=(
            "Review API changes for compatibility and security. "
            "End with APPROVED or NEEDS CHANGES and evidence."
        ),
    )
)
```

For repository plugins, export `SUBAGENT_TYPES` (and, for lifecycle rules,
`SUBAGENT_HOOKS`; see [Start and stop hooks](#start-and-stop-hooks)) from a Python file under
`.agenthicc/tools/` or `~/.agenthicc/tools/`. Session discovery registers those
specs into that session's registry, rather than mutating a process-wide registry.
Direct plugin code that registers into `DEFAULT_REGISTRY` remains a deprecated
compatibility path; sessions snapshot registrations made before construction,
so registering later does not change an active session. The runtime registry is
built from built-ins, plugin types, and discovered Markdown agent definitions.

The role's names must match the names of tools actually passed in
`all_tools`. A role allow-list is not a way to discover or bypass tools. A
custom `SubagentAggregator` may combine all successful results for one role
into one plain-text section; aggregators should be deterministic and must not
perform side effects.

## Troubleshooting checklist

### The parent never calls `spawn_subagents`

This is a model decision, not automatic orchestration. Confirm that the tool
appears in the parent provider request and that the task prompt explains when
delegation is useful. In a phase with an explicit tool allow-list, include
`spawn_subagents` in that list.

### The tool is not present in the provider request

Inspect the active mode, workflow phase tool policy, capability exclusions, and
plugin registry. `AgentTurnRunner._build_agent()` injects the tool after the
initial session tools are assembled, then repopulates the agent metadata. A
phase-specific `allowed_tool_names` set can still exclude it.

### An implementer says it completed but `ok` is false

Read `stop_reason` and `error_code`. `missing_mutation` means the model never
made a successful mutating call (it described the change instead).
`mutation_refused` means it tried and the runtime refused: the message names the
tool and the code (`approval_denied` — a person or broker said no;
`blocked_by_mode` — Plan mode; `outside_workspace`). `output_truncated` means
the reply was cut off at the output-token limit. The `blocked_calls` field lists each
refusal.

### A task is refused with `unavailable_types`

A type that must change files (`implementer`) or act (`executor`, `tester`) is
refused when the session has no usable tool that could do so — for example
`implementer needs a file-changing tool but the Plan policy blocks it`. The
refusal happens at admission, before any worker or provider call, and the type
is tagged `unavailable in this session` in the tool description. Choose a
mode or policy that permits investigation, or run the implementation phase with the
intended mode and tools exposed.

### Safe mode does not show an approval

The child must be created from the normal session turn path so the parent
approval service is passed into `make_spawn_subagents_tool`. Test-only callers
that provide `AppState` but no approval service have no service to display a
prompt. Headless callers should supply their explicit approval adapter.

### A worker "succeeded" but the file it wrote is missing

Check the worker's `tool_calls`: a write that ran is listed there and in
`changed_paths`. A reply that shows `write_file` markup as text means the
provider leaked its call format; the worker now gets one correction and fails
with `unexecuted_tool_call` if it repeats it (see
[Role-specific success rules](#role-specific-success-rules)). Also check that
the parent mode exposes the write tool: in Plan mode no worker receives one.

### Two workers edited the same file

With `subagents.isolation = "shared"`, or in a directory that is not a git
repository, workers share one workspace and the last write wins — the digest
says `=== Note ===` when isolation was wanted but unavailable. In a repository
each worker has its own worktree: the first to finish is applied and the other
is `integration_conflict`, with its work kept on the branch the evidence line
names. Re-run that task against the new state, or inspect the kept worktree.

### Orphaned worktrees

A pool removes its worktrees when it ends. Only a crash can leave one behind.
`git worktree list` shows them, `git worktree prune` clears the ones whose
directories are gone, and `git branch --list 'agenthicc/*'` lists their
branches. A worktree named in a worker's `NOT applied` evidence line is kept on
purpose; remove it with `git worktree remove <path>` and `git branch -D <branch>`
when you no longer need it.

### A repeated call returns old results

Check role, task, and context. The effective type schema and routing policy are
also part of the fingerprint. The cache is intentionally order-insensitive and
only stores complete pools; structured values are revalidated before reuse. A
pre-fix cache record using the old role/task-only fingerprint will not match the
new key and will be safely re-executed.

### The provider returns a 400 or tool-schema error

Inspect the actual decorated metadata rather than a separately regenerated
schema:

```python
metadata = spawn_subagents.__lauren_ai_tool__
print(metadata.parameters["input_schema"])
```

The task item must require only `type` and `task`; `context` is optional. Use
canonical keys and ensure the provider supports arrays of objects and enum
values. The repository has a regression test for this boundary in
`tests/unit/test_lauren_integration_boundaries.py`.

## Test coverage

The subagent tests intentionally use deterministic Lauren mock transports:

| Test | Coverage |
|---|---|
| `tests/unit/test_subagent_pool.py` | registry, role policy, aggregation, validation, pool orchestration |
| `tests/unit/test_subagent_resume.py` | fingerprinting, complete/partial cache behavior, context-sensitive cache keys |
| `tests/unit/test_lauren_integration_boundaries.py` | generated/decorated tool schema boundary |
| `tests/integration/test_subagent_tool_execution.py` | real worker runner, tool dispatch, mutation evidence, Safe approval |
| `tests/integration/test_subagent_executor_integration.py` | workflow-compatible executor role |
| `tests/e2e/test_subagent_executor_e2e.py` | user-facing aggregate contract |
| `tests/integration/test_subagent_panel_agx08.py` | live rows, transcripts, stopping one worker, named approvals, provider requests unchanged by the panel |
| `tests/unit/test_subagent_panel_agx08.py` | transcript bounding and redaction, panel rows, the focused panel, transcripts, the approval prompt |

Run the focused suite with:

```bash
./.venv/bin/pytest \
  tests/unit/test_subagent_pool.py \
  tests/unit/test_subagent_resume.py \
  tests/unit/test_lauren_integration_boundaries.py \
  tests/integration/test_subagent_tool_execution.py \
  tests/integration/test_subagent_executor_integration.py \
  tests/integration/test_subagent_panel_agx08.py \
  tests/unit/test_subagent_panel_agx08.py \
  tests/e2e/test_subagent_executor_e2e.py -q
```

For a release check, run the repository's full unit, integration, E2E, lint,
format, and type-check commands from `AGENTS.md`.
