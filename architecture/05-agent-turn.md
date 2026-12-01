# 05 — One agent turn

A turn is one user message (or one runtime wake) answered by the model, with
however many tool calls that takes. `AgentTurnRunner` in
`runners/agent_turn.py` runs it. `AgentTurnContext` in
`runners/agent_turn_context.py` carries its configuration.
`_run_agent_turn(...)` is the function every caller uses: the TUI, the headless
runner, the background worker and every workflow runner.

## The sequence

`AgentTurnRunner._run_impl` does this, in order:

1. Return with an error event if no provider is configured.
2. `_resolve_model`: pick the model for this turn.
3. `_emit_intent_created`: the kernel gets an `IntentCreated` event.
4. `_begin_conv_turn`: the TUI's conversation starts a turn.
5. Check that the session memory supports tool transactions, and register
   lauren-ai signal handlers (tool started, tool complete, exchange repaired).
6. `_inject_mentions` and `_inject_skills`: `@file` content and matching skills
   are added to the prompt.
7. `_build_agent`: assemble the agent, its tools and its hooks.
8. `_stream`: run the provider loop.
9. Always emit `IntentStatusChanged` (`complete` or `failed`), so an intent
   never stays pending after an exception.

Before step 1, `AgentTurnRunner.run` reads the project instruction files
(`project_instructions.py`, SUBAGENT-32) and binds the block
for the whole turn. `_build_agent` appends it to the stable base of the system
prompt, after the base prompt and MCP server instructions and before anything a
workflow phase adds, so it is the same bytes in every request of the turn.
`~/.agenthicc/AGENTS.md` is always read; the working directory's `AGENTS.md` and
`CLAUDE.md` only when `ExtensionTrust.workspace_decision` has an answer for the
directory (the "Work in this directory?" dialog). Headless, background and
detached sessions read the same stored answer. `[instructions] enabled = false`
turns the block off for the turn and for its workers. Nothing derives a tool,
capability, approval or path from the text.

## What lauren-ai does and what agenthicc does

| lauren-ai | agenthicc |
|---|---|
| Provider transport and streaming | Chooses provider, model, effort and credentials |
| The request / tool-call / tool-result loop | Decides what the tools are for this turn |
| Tool dispatch and hook ordering | Supplies the hooks (gates) |
| Short-term memory API | Journals it (`memory/journaled.py`) |
| Signals for tool lifecycle | Turns them into TUI rows and kernel events |

`tools/executor.py` and `tools/hooks.py` are adapters over lauren-ai's executor
and hook contracts. They are not a second lifecycle.

## The tool hook chain

`_build_agent` builds a list of hooks and passes it through
`order_global_hooks` (`tools/approval.py`). The resulting order is:

1. Ordinary hooks (anything that may rewrite a tool's input).
2. Fail-closed gates, in their own order: `PhasePoolGate` (in a workflow phase
   that owns pools), `ToolCapabilityGate`, then `ApprovalGate`.
3. One `ToolContractHook` last, so every other hook sees the raw result and the
   provider sees the completed result envelope.

Gates run after input-rewriting hooks on purpose: a gate must decide on the
input the tool will actually receive. See
[06-tools-and-security.md](06-tools-and-security.md).

## The tool boundary

The point just after a batch of tool calls returns is the only place the
runtime adds something to a running turn. A runner subclass
(`_QueuedInputRunner`) overrides `_execute_tools` and, after the tools return:

1. Claims pending runtime notices from the turn's `NoticeSource`.
2. Otherwise claims the next queued user message.
3. If either exists, commits the tool results to memory first
   (`runners/tool_boundary.py`), then appends the notices, then the queued
   message.

Committing first keeps the provider sequence valid:
`assistant(tool_use) -> tool_result -> user`.

```mermaid
sequenceDiagram
    participant M as Model
    participant R as AgentTurnRunner
    participant H as Hook chain
    participant T as Tool
    participant N as NoticeSource
    M->>R: tool calls
    R->>H: before_tool_call
    H-->>R: proceed or abort
    R->>T: execute
    T-->>R: result
    R->>N: claim()
    N-->>R: notices (finished pool, finished terminal)
    R->>R: commit results, append notices, append queued input
    R->>M: next request
```

## Context a turn runs in

A turn's collaborators are bound in `ContextVar`s, so tools reach them without
changing their model-facing signatures and a subagent worker can bind its own:

| Binding | Module | Carries |
|---|---|---|
| Notice source and delivery guard | `runners/agent_turn_context.py` (`bind_turn_notices`) | What is announced to this turn |
| Queued input source | `runners/agent_turn_context.py` | The next user message |
| Background task owner | `runners/agent_turn_context.py` | Who owns tasks the turn starts |
| Workspace access policy | `tools/workspace_access.py` | The paths this turn may touch |
| Terminal manager, wait policy, foreground offer | `background/terminals.py` | Owned processes for this turn |
| Workflow execution identity | `runners/workflow_execution_context.py` | Run id, policy, model request |
| Last provider request | `subagents/fork.py` (`PrefixRecorder` on the active runner's transport, under `AnswerTap`) | The system text, tool names, model, options and messages a `fork: true` worker repeats (SUBAGENT-33) |
| Project instruction block | `project_instructions.py` (`bind_project_instructions`) | The `## PROJECT INSTRUCTIONS` text this turn's system prompt carries; a worker reads the same bytes |
| Phase pools | `subagents/phase.py` | Pools a workflow phase owns |

A subagent worker rebinds several of these to `None` or to its own values, which
is how it is kept out of the parent's notices and Ctrl+B offer.

## The answer as it is written (UXR-03)

lauren-ai's runner collects a whole provider step before it yields any of it (a
step that fails half-way is retried, and a consumer handed the failed attempt's
text would show it twice). The deltas the loop in `_stream_once` sees therefore
arrive together, at the end of the step, and the one `text` event written there
is the whole answer. To show the answer while it is written, `_build_agent`
wraps the runner's transport in `runners/answer_tap.py` (`AnswerTap`), where the
deltas still arrive one by one:

```text
provider -> AnswerTap -> lauren-ai runner (buffers a step) -> _stream_once -> text event
                |
                +-> ConversationStore.stream_answer(turn id, delta)
                        | AnswerStream (tui/workspace/streaming.py, at most 20 a second)
                        +-> emit_stream_commit: finished blocks -> ScrollBufferAppender, once
                        +-> streaming_text: the block in progress -> the live region
```

- `AnswerStream` cuts the text with `split_blocks` / `split_committable`: never
  inside a fenced code block, a `|` table or a list item, and a block longer than
  40 rows commits its first 32 (the rest carries the fence's opening line or the
  table's header, so it renders as the same block). It keeps only the uncommitted
  text, so the cost of a delta and of a frame does not depend on the answer's
  length. `[ui] screen_reader` commits whole paragraphs only and publishes no tail.
- The appender prints a committed block once, keyed by the turn id and the
  answer's character offset. The `text` event that ends the message (written at
  the stop reason, as before) prints only the part after what was printed; a
  log replayed or paged into `/history` has no streaming state and prints the
  event whole.
- When a try ends without its message (Esc, or a provider failure) the tap
  writes the one `text` event for it: the text so far, `"interrupted": true`
  (and `"incomplete": true` when it was not the user), before the turn's
  `error` and `turn_complete` events. The appender prints the rest and a dim
  `(interrupted)` or `(incomplete)`. A retried try writes its own such event, so
  the retry's text appears below it from its start. Older readers ignore both
  flags.
- `[ui] stream_text = false` gives the runner no tap: nothing else changes in the
  turn, and the answer prints once, when the message ends.

## Failure and retry

- `runners/retry.py` retries transport errors with scoped memory recovery.
- Each retry is one durable conversation event (`network_retry`,
  `provider_recovery_retry`, and the `system` text of a lauren-ai provider-step
  retry). `tui/retry_episode.py` folds a run of them into one retry episode when
  a transcript is drawn, and the turn folds its own to count the attempts and
  requests its final failure states. The live line is the store's `retry`
  signal (`ConversationStore.begin_retry`, `begin_step_retry`, `end_retry`).
- A failure of the ChatGPT plan provider (PRD-268) is read first through
  `providers/chatgpt/errors.plan_error_of`, which turns lauren-ai's transport errors (and a
  failure of the token source) into a typed `ChatGPTPlanError` carrying OpenAI's code, status,
  parameter, request id and a `retryable` flag. Both retry classifiers in `runners/agent_turn.py`
  consult it first: a plan error never consumes the irrecoverable-error budget, and only the
  infrastructure rows retry. `chatgpt` is built on lauren-ai's `provider="openai_responses"`
  transport with agenthicc's policy (`providers/chatgpt/policy.py`) as `ResponsesOptions`, and
  lauren-ai's SDK-level retry is forced to zero for it. The account kind picks the route
  (`policy.route_for`): a browser sign-in uses `api.openai.com/v1`; a device-code sign-in uses
  Codex's `chatgpt.com/backend-api/codex` with `chatgpt-account-id` and `originator` headers and
  without `max_output_tokens`.
- `runners/failure_kinds.py` classifies a turn or provider error and supplies
  the copy the user reads. An error raised inside a provider SDK while it read a response is
  `provider_protocol`, which no retry budget spends on.
- `runners/failure_trace.py` is the identifiers-only projection of an exception (raise site,
  cause types) that the error event, headless JSON and the journal carry, and the writer of the
  redacted, bounded records in the owner-only diagnostics log: an unexpected failure's
  traceback, one line per scheduled retry, and a swallowed failure once per session and site.
- Cancellation is propagated through the whole provider and tool loop
  (`_PROPAGATE_TOOL_CANCELLATION`), so Esc stops the turn after the running
  command has cleaned up its child process.
- An interrupted tool exchange is repaired deterministically on the next turn
  (`memory/tool_history.py`).
- `runners/durable_ledger.py` and `runners/run_coordinator.py` let a resumed
  turn replay tools that already ran instead of repeating their side effects.
