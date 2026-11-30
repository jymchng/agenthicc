# Workflows

A workflow is a Python plugin that defines a named sequence or graph of agent
phases. A phase chooses an agent role, prompt context, capability ceiling, and
transition rules; the runner supplies the session's tools, memory, approvals,
and model configuration.

All direct turns and workflows in one interactive session use one
`SessionConversation`: its stable `conversation_id` is the session ID and its
journal-backed provider memory is reused across phase turns. The reactive
`ConversationStore` is only the display projection. Workflow phase state stays
in a typed workflow context and is checkpointed separately when the runner
supports resumable state.

### Call a workflow and return

`/workflow <name>` selects the base workflow for subsequent messages.
`/workflow` shows the active frames and `/workflow stack` includes run IDs
and origins.
`/workflow reset` returns the base to the active mode’s default.
Use `/workflow call <name> <intent>` to run a child for a specific task.
The session suspends the parent, runs the child, then gives the parent one
turn containing the child’s summary, phase outputs and publication receipts.
The session publishes and reloads approved artifacts before that turn.
The transcript marks workflow entries, returns, abandonments, and publication
with `●` headings. Event details start at the left edge of the transcript.

The child inherits the parent’s capability ceiling and approvals. While a
child is active, the base selection is locked. If the child pauses, use
`/workflow resume` to continue it or `/workflow return --abandon` to return
to the parent with an abandoned result. The default depth is four child
frames. Set `workflows.max_stack_depth` to change it.

### Let the agent call a workflow

The agent can use `list_workflows` to find callable workflows that fit its
current frame and permissions. It can then use
`enter_workflow(workflow, intent, params=None)` to request one. The optional
parameters are a map of strings validated by the target workflow. The session
starts the child after the current agent turn finishes successfully and
delivers the result to the parent when the child returns. `workflow_status`
shows the current phase and recent returns.

Safe mode asks the operator before accepting the entry. Plan mode allows
workflows whose declared phases stay within its read-only ceiling. Headless
agent entry excludes workflows that declare an interactive human gate.
Workers can inspect their own workflow status.

The model's capability catalog lists workflows admitted by the current frame,
model-invocable skills, and newly published tools available to that agent.
Use `/catalog` to inspect the same text. The catalog is bounded to 1,500
characters and points to the inventory tools when entries are omitted.

Set `WorkflowPlugin.invocation` to a `WorkflowInvocation` declaration to opt
in. Supply `when_to_use` and `returns` for discovery, set
`agent_callable=True` for model entry, and set `interactive=True` when the
workflow needs a human decision. `allows_child_workflows=True` lets an active
workflow call another workflow. Its runner needs checkpoint support so the
session can resume the same run. Use `reentrant=True` only for workflows that
support repeated frames on the same stack. Changes to this declaration affect
checkpoint compatibility.

After a restart, `/workflow resume` offers the deepest recoverable child in
each saved chain. The caller stays suspended until the child returns. A
missing caller is reported and the child is offered as a base workflow.
Cycles and chains deeper than the configured limit are reported as recovery
errors. A compatible checkpoint from before workflow stacks resumes at its
saved phase as a single base workflow. Resume still checks the checksum,
workflow definition, phase topology, and session identity.

If the session stops after recording a return, reopening the session
continues the parent turn using the same return key. A journal entry
that already accepted this turn is reused on recovery.

### Outer session ownership

The workflow lease is nested inside the durable session owner lease. The TUI,
headless workflow runner, session picker, and background attach path first
claim `<session-id>/.owner`; only after that succeeds may they restore the
conversation/journal or construct a workflow. A workflow phase and its tools do
not acquire another session lease: they inherit the one held by the parent
`SessionContext`. The existing `<run-id>/.claim` is still acquired separately
before a resumable workflow executes.

```text
select --continue / --resume / picker
  -> SessionOpenCoordinator claims session .owner
  -> restore SessionConversation and workflow checkpoint
  -> WorkflowRunHandle claims workflow .claim
  -> execute turns, tools, and phase transitions
  -> close resources, release workflow claim, release session .owner
```

This ordering prevents two terminals from replaying or writing one durable
conversation. A busy newest session never silently falls back to an older
session or starts a new one. The losing process receives the typed
`session_already_active` diagnostic before TUI, LLM, tool, or transcript
startup. Session owner records are reclaimed only after local process death is
provable; timestamps are diagnostic, not a stale-lock timeout.

### Pause, crash recovery, and `/workflow resume`

Workflow checkpoints live under the session directory and point to the same
journal-backed `SessionConversation`; they do not copy provider messages. A
checkpoint is written before the first phase turn, on every phase/state entry,
after a transition/artifact boundary, during pause finalization, and at the
terminal boundary. If the process disappears while a checkpoint is `running` or
`resuming`, the next `--resume <session-id>` marks it interrupted, validates the
plugin fingerprint, profile, workspace, journal cursor, and typed context, and
offers it without invoking the model.

Use `/workflow resume` to continue the current paused child, or the latest
eligible recoverable run at the base. Pass a run ID to select a saved base run.
An ordinary message continues the selected
paused run using the same policy as an Esc pause; it never silently creates a
fresh phase-one run. Use
`/workflow reset` at the base to return subsequent turns to the active mode's
default workflow. Use
`/workflow reset <run-id>` to write a terminal discarded checkpoint for a
saved run that is not currently attached. For a paused `create_workflow` run
with a pending authoring transaction, reset first restores the approved original
package and trust records or removes the first-generation candidate. An already
committed package is retained. Reset refuses to discard the run if a pending
run-owned authoring transaction cannot be verified and restored. The same
package cleanup happens before an incompatible but structurally valid checkpoint
is recorded as discarded. A live claim prevents two
TUI/headless owners from executing one run at once, while a claim from a
provably dead local process can be reclaimed. Claim publication is atomic and
records a process-start identity where the host supports it, so a half-written
claim, zombie, or reused PID cannot strand a recoverable run. If the message
contains `run_already_claimed`, another live agenthicc owner still has the run;
close that process or resume the run there before retrying. The protection is
intentional: forcibly taking a live claim could duplicate tool side effects.

When multiple workflows are recoverable, omitted-ID resume selects the newest
durable checkpoint by activity time, checkpoint revision, and a stable run-ID
tie-breaker. The TUI recovery notice still wraps the complete run IDs instead
of ellipsizing them. Copy one into `/workflow resume <run-id>` when you need to
select an older run deliberately.

Both omitted-ID and explicit-ID resume refresh and revalidate the durable
checkpoint before claiming it; startup discovery is only a snapshot. The
latest selector never uses directory order or filesystem mtime. The TUI also
resolves a unique run ID copied from a claim diagnostic (including
the trailing ID in `tui:...:<run-id>`) and common terminal-font substitutions
such as `O`/`0` and `l`/`1`. It always resumes the canonical stored ID and never
uses these substitutions when they would match more than one run. A claim
conflict leaves the selected handle attached, so the same `/workflow resume`
command can be retried after the live owner exits.

The recovery data flow is:

```text
checkpoint.conversation_id
  → SessionConversation.open()
  → fold conversation-journal.jsonl + repair incomplete tool tail
  → context_from_payload(..., memory=session.memory)
  → claim WorkflowRunHandle
  → WorkflowConfig(session_memory=session.memory, conversation_id=session.id)
  → runner.resume(typed_context)
```

### Provider profile selection during resume

A workflow checkpoint stores the selected provider profile, a fingerprint of its
non-secret routing identity, and bounded origin/history labels. Credentials are
resolved from the current configuration each time; credential values are never
written to the checkpoint. Recovery discovery does not reject a run merely
because its saved profile differs from the session default.

`/workflow resume [run-id]` inherits the saved profile. If that profile is no
longer configured, or its provider/model/endpoint binding changed, resume stops
before provider dispatch and leaves the checkpoint untouched. Choose a current
binding explicitly with `/workflow resume [run-id] --profile <name>`. Use
`--profile none` to acknowledge the current legacy `[execution]` settings.
Headless callers can make the same explicit choice with
`--set execution.profile=<name>` (or an empty value for legacy settings).

A successful selection is persisted with the `resuming` transition before the
workflow runner is built. If that checkpoint write fails, the prior paused
checkpoint and profile binding remain authoritative, the run claim is released,
and no workflow phase starts. Provider runners are forked lazily for the
selected execution settings, without constructing the session's previous
provider configuration.

A successful interactive base-frame `/workflow resume [run-id]` also selects the workflow
stored in that validated checkpoint for the rest of the current TUI session.
The footer shows the same `⬡ workflow-name` selection, and subsequent ordinary
messages use it instead of a different invocation selection or mode default.
This selection remains after the resumed run completes, pauses again, or
fails. Choose another workflow with `/workflow <name>` or clear the selection
with `/workflow reset`. Merely discovering a checkpoint, an ambiguous lookup,
or a failed claim/restore does not change the current selection.

Corrupt checkpoints, incompatible plugins/profiles/workspaces, cursor drift,
and unrecoverable tool tails stay on disk for diagnosis and produce a stable
error plus a reset/reload action. They are never replaced by a new run.

Checkpoint identity is schema-aware. `WorkflowCheckpoint.workflow_name` is
always the workflow that owns the run. The framework validates a restored
generic `WorkflowContext.workflow_name` as that owner, but it does not infer
identity from a field name on other typed contexts: for example,
`CreateWorkflowContext.workflow_name` is the slug being authored and is
preserved as domain data. A custom workflow that also stores its owner identity
inside its context can opt in by overriding
`WorkflowPlugin.checkpoint_context_owner_workflow_name(context)`; return the
owner string to validate it, or `None` when that context carries no separate
owner identity. The run ID is checked when the restored context provides one.
These rules do not relax checkpoint owner, plugin fingerprint, topology,
phase/index, conversation, journal, or claim validation.

Provider-step recovery is separate from workflow recovery. A workflow resume
may record `turn_recovery_started` while it rehydrates the shared journal, but
that marker is non-terminal: a crash during rehydration leaves the interrupted
turn discoverable on the next attach. Only the resumed turn's successful
completion writes the terminal `turn_recovered` marker. This prevents a restart
window from hiding the very history it is meant to preserve.

### Provider history blocked during session open

The durable session and provider conversation have separate readiness. If a
tool-history repair candidate fails Lauren-ai's validator, Agenthicc still
opens the session for transcript and checkpoint inspection, but blocks direct
turns and workflow resumes before provider I/O. The notice includes only safe
validator issue codes. Use `/history repair` to retry a deterministic local
repair; it validates a detached candidate and commits it atomically. Duplicate,
orphan, or otherwise ambiguous results are never guessed or removed. A corrupt
JSONL tail is reported as `journal_corrupt` and is not auto-truncated; preserve
the original journal and restore only from a known-good backup.

For a uniquely identified unanswered tool call, repair records an explicit
interruption error result (not a fabricated tool success) even if a crash
occurred before the exchange-start receipt was written. This closes the
assistant-call/start-receipt crash window. `/workflow resume` retries this same
local repair before dispatching the saved checkpoint; if validation still
fails, it leaves the workflow checkpoint untouched and sends nothing to a
provider.

After history becomes provider-ready, explicitly resume the existing workflow
checkpoint. A failed `make_book` chapter phase with the exact
`chapter N never confirmed completion` failure resumes at that chapter's
saved index. Agenthicc validates the canonical chapter and referenced assets
with the same gate used by `confirm_chapter_complete`; a valid artifact gets
one idempotent receipt, while an invalid/missing artifact retries only that
chapter. Earlier chapter receipts and artifacts remain untouched.

### A phase that gives up says why

A phase is retried when its turn ends without its transition tool being called.
From the second attempt on, the transcript shows a line such as
`⟳ implement: attempt 3 of 5; goal_implemented() was not called`, so the budget
being spent is visible.

When the attempts are used up the run pauses, and the transcript ends with an
error row that names the workflow, the phase and the reason, for example:

```text
✗ goal_flow stopped in phase 'implement_goal': implement phase never called
  goal_implemented() in 5 attempts. Run 5943da87 is saved.
  /workflow resume 5943da8732234ebca825d5e97570910b to try again.
```

The row is a conversation event, so it also appears in `/replay`, the session
export and the agents hub detail page. The short pause notice mentions a
provider only when a provider error caused the pause.

A runner reports this with two helpers from `agenthicc.workflows.phase_lifecycle`:
`announce_phase_retry(conversation, phase=, attempt=, max_attempts=,
expected_tool=)` at the top of each attempt, and
`phase_exhausted_reason(phase, expected_tool, attempts)` for the context's
`fail_reason`. A runner that sets any other `fail_reason` text still gets the
error row, with that text.

### How `goal_flow` spends its attempts

`goal_flow` tells two kinds of unfinished attempt apart by what the runtime saw
the agent do, not by what the agent said:

| The attempt ended with | It is continued with | Budget it uses |
|---|---|---|
| No tool run (the agent only talked) | "You have not called `<tool>`. If the work is done, call it now; if it is not, continue the work and call it when it is." | `max_phase_attempts` (default 5) |
| At least one tool run or file change | "Continue the work. Call `<tool>` when this phase is complete." | A separate budget of three times `max_phase_attempts` (default 15) |

So an agent that is still working when a turn reaches its limit keeps going,
and one that will never call the tool still stops after five tries. The
transcript shows `⟳ implement: continuing (2 of 15); …` for the first kind and
`⟳ implement: attempt 2 of 5; …` for the second.

Set the budget in the configuration; an invalid value means 5 and the most is 20:

```toml
[workflows.goal_flow]
max_phase_attempts = 8
```

When a budget is used up in an interactive session, `goal_flow` asks once
before giving up: **Keep trying** (the phase starts again with a fresh budget,
at most three times for one goal and phase), **Skip this goal** (offered while
a goal is being implemented or verified; it uses the same skip as
`skip_phase`), or **Stop and save the run**. No answer, a cancelled question,
and every headless, background or replayed session mean stop: the run pauses
with its reason, which now ends with how far it got, for example
`…; goals: 3 verified, 1 active, 2 pending`.

`agenthicc.workflows.phase_attempts` provides this for any runner:
`PhaseAttempts` is the loop of a phase (`open`, `begin()`, `reminder(call)`,
`reason()`), and `ask_before_giving_up()` asks the question.

### Workflow errors are saved before the TUI returns to idle

All workflow setup, phase, provider, tool, timeout, cancellation, and other
ordinary exception types pass through one idempotent failure finalizer. The
exception class is diagnostic metadata, not a recovery policy. The finalizer
captures a bounded, redacted diagnostic and the latest safe typed context before
it publishes the outcome:

```text
plugin/workflow setup
  -> durable run_id + bootstrap checkpoint
  -> typed context attached before first provider/tool call
  -> phase/provider/tool/timeout error
  -> classify error and capture phase/iteration/artifacts
  -> typed checkpoint(status=paused, failure_kind=...)
  -> release live claim after persistence
  -> /workflow resume <run-id>
  -> validate conversation/tool tail and call runner.resume(context)
```

Ordinary workflow exceptions use `status="paused"` with `pause_reason`,
`failure_kind`, the last safe boundary, and an incrementing error revision.
They are listed by the recovery coordinator and can be resumed at the same
phase. Timeouts, validation errors, tool failures, and cancellations are
handled by this path too; they do not merely close the visible turn.
`WorkflowFailureKind` supplies the stable category vocabulary; unknown custom
labels are normalized to `workflow_error` rather than becoming ad hoc recovery
states.

#### A workflow exception never means “start at INIT”

An HTTP 429 is one example of a failure of the current provider step, not a
request to construct a new workflow. The same rule applies to tool errors,
timeouts, `ValueError`, `OSError`, cancellation, and unknown workflow
exceptions. The session owner first synchronizes the durable handle cursor with
the runner's typed context, then writes the paused checkpoint and releases the
live run claim. On the next `continue`, `/workflow resume`, `--continue`, or
`--resume`, the recovery coordinator selects that exact `run_id`, reloads its
newest checkpoint, and dispatches `runner.resume(restored_context)`:

```text
phase P provider/tool/workflow operation
  -> ordinary exception (429, timeout, ValueError, OSError, ...)
  -> sync typed context.current_phase = P
  -> checkpoint(session_id, run_id, phase=P, status=paused)
  -> release run claim
  -> select the same run_id after restart
  -> rehydrate the same context and shared conversation
  -> runner.resume(context) at P
```

`INIT` is selected only for an explicitly new run, or when the actual saved
cursor is `INIT`. Session transcript restoration by itself is not workflow
restoration, so a missing, ambiguous, corrupt, or incompatible workflow
checkpoint is reported as a recovery diagnostic; it is never silently treated
as permission to start another run. A successful transition from `P` to `Q`
is checkpointed before `Q` begins, so an error after that boundary resumes at
`Q`, while an error before the boundary resumes at `P`.

If an error happens before a typed context exists, the store writes a mode-600
`recovery-error.json` diagnostic beside the run checkpoint when possible. This
fallback contains only the run/workflow identity, an intent digest, phase
location, and sanitized error metadata. It is diagnostic-only and is never
offered as resumable. The TUI explicitly tells the user whether
`/workflow resume` is safe instead of silently claiming that a failed run was
saved.

#### A checkpoint that cannot be written does not end the run

The pause checkpoint itself can fail to write: the disk is full, or the context
holds a value its codec cannot encode. That failure is not final.

1. The write is tried once more.
2. If it fails again and an earlier checkpoint of the run is on disk, the run
   is `paused` on that checkpoint. The handle goes back to its phase, context
   and counters, so `/workflow resume` continues from the same place in this
   process as it would after a restart.
3. The transcript gets an error row that says so, for example
   `code_plan: The latest state could not be saved (OSError: [Errno 28] No space
   left on device); resuming continues from phase 'execute' as of 2026-11-29
   10:15:02 UTC. /workflow resume <run-id> continues from there.` A headless run
   reports the same sentence in its result's `error`.
4. `recovery-error.json` records the sentence and the checkpoint revision it
   refers to, marked `resumable`. The run is still offered by `/workflow resume`
   after a restart, and the startup notice repeats the sentence. The next
   successful save of the run removes the record.

Only a run with no earlier checkpoint at all becomes `failed`. Work done after
the checkpoint a resume continues from is done again, except tool calls that
completed: those are replayed from the journal, not repeated.

A failed write at a phase boundary is raised to the same finalizer and handled
the same way. It no longer switches checkpointing off for the rest of the run.
A failed *completion* checkpoint is different: the run finished, so its older
checkpoint is marked diagnostic-only and is not offered for resume.

Error finalization releases the live claim after the checkpoint or fallback is
durable. A deliberate same-process Esc pause may retain its in-memory owner
claim for the existing fast resume path; terminal completion, failure, reset,
and clean shutdown release it.

The framework creates the durable run identity before `build_params()` and
`build_runner()`. Custom plugins may implement
`WorkflowPlugin.create_initial_context(intent, run_id, memory)` to provide
typed state even earlier; the framework always supplies the already-open
session memory and never serializes that object. Generated workflows are
validated to attach typed context before their first provider/tool call, avoid
terminalizing ordinary errors themselves, re-raise broad exception handlers
instead of silently returning, and use a true `resume(context)` dispatch path.

Workflow runners also inherit the parent session's immutable
`WorkspaceScope` and live `WorkspaceAccessPolicy`. A custom workflow does not
need to reimplement Safe/Plan/Yolo path handling: filesystem, mention, and
command tools receive the same policy, and a live mode change is evaluated at
the next access. Generated or plugin workflows should pass the existing
`WorkflowConfig` through to phase turns rather than reconstructing a root from
`os.getcwd()`.

There are two supported authoring levels:

- A `WorkflowPlugin` with `PhaseSpec` values uses the generic
  `WorkflowRunner`.
- A plugin can override `build_runner()` and provide a custom
  `BaseWorkflowRunner`, which is how the built-in `code_plan` workflow and
  composite workflows add specialized behaviour.

### What a resume restores

A resumed run does not continue from the instruction it was executing. It
re-enters a phase. This table says what comes back, what starts again and what
is gone.

| | What | How |
|---|---|---|
| Restored | The run's typed context | Decoded by the workflow's checkpoint codec |
| Restored | The phase cursor: phase, index, iteration | From the checkpoint, checked against the workflow's topology |
| Restored | The conversation | The session journal; a checkpoint only points into it |
| Restored | Results of tool calls that completed | Replayed from the journal's ledger, not executed again |
| Restored | Counters recorded with `set_phase_counter` | The checkpoint's `phase_progress` |
| Restarted | The current phase's turn | The phase is entered again from its beginning, with a resume instruction |
| Restarted | Counters a runner keeps in local variables | An attempt loop starts again at its first attempt |
| Not restored | Background terminals | The agent is told what became of each one (below) |
| Not restored | Subagent pools that were running | Marked interrupted and announced; never run again automatically (below) |
| Not restored | Live browser pages | The checkpoint keeps only the browser manager's metadata; the next browser operation opens live state again |
| Not restored | A turn that a runtime notice started | It is recorded as aborted and is not driven again; a notice that had not been delivered is still pending |

A direct agent turn (the status line calls it `workflow default`) is not a
workflow and has no checkpoint. It is resumed from the journal on `--resume` or
`--continue` when it started and never completed: the user message is submitted
again and completed tools are replayed. A turn the user cancelled or that failed
is not resumed.

#### Counters that must survive a resume

A phase that a resume re-enters starts from its beginning, so a counter held in
a local variable starts again too. That is right for most counters and wrong
for a budget a restart would refill. A runner keeps such a counter on the run
handle:

```python
handle = config.workflow_handle
attempt = handle.phase_counter("attempts") + 1   # 0 when the phase saved none
handle.set_phase_counter("attempts", attempt)    # saved with the run now
```

The counters belong to the current phase. They are written into every
checkpoint (`phase_progress`), read back when the run is rehydrated, and cleared
when the run enters a different phase. A name is at most 64 characters, a value
is a non-negative integer, and a phase records at most 32. No built-in uses one
yet: whether `goal_flow`'s attempt count should is decided in PRD-275.

#### Terminals an earlier process left behind

A background terminal that was running when the previous process died is
`orphaned`. agenthicc never reattaches to it and reads no more of its output.
The resumed session tells the agent once, at its next turn boundary, what
became of the process:

| The process | The notice says | `stop_terminal` |
|---|---|---|
| Is still running, and is provably the one the terminal started | Its pid, its command and working directory, the last recorded output, and the choice: stop it or leave it | Stops its process group (SIGTERM, then SIGKILL after the grace period) and records the terminal as `stopped` |
| Is gone | That it is no longer running, with the last output recorded before the restart | Reports `gone`; nothing is signalled |
| Cannot be identified: a process has its pid, but no start identity was recorded or the platform exposes none | That agenthicc cannot confirm it is the same process | Reports `unverified`; nothing is signalled |

The proof is the process's start identity, recorded when the terminal started
(on Linux, the boot ID and the start time in `/proc/<pid>/stat`). A pid that was
reused by another process has a different identity, so it is never signalled.
Nothing is stopped at resume: the agent, or you, decide. An orphan the agent
has not been told about stays pending across further restarts; once the notice
is in the session journal it is not repeated.

#### Subagent pools a restart interrupted

A pool that was running is marked `interrupted`, and nothing in it is run again.
The agent is told once, in one notice for the pool:

```text
Subagent pool 5943da87 was interrupted when the session stopped. Finished before
the stop: explorer #1 (ok), tester #1 (failed). Did not finish: tester #2.
Nothing was run again. Call collect_subagent_results(pool_id="5943da87") to read
the finished results. Start an unfinished task again with spawn_subagents only
if it is still needed: a worker that did not finish may have left partial
changes.
```

The notice covers background pools and pools a workflow phase owns. A
foreground pool belongs to a turn that is resumed: when the model issues the
same `spawn_subagents` call again, it gets the pool's `interrupted` result back
instead of a new pool.

A phase that owned an interrupted pool is told before it can move on. Its
resumed turn starts with the notice, and its transition tools are refused with
`subagents_pending` until the pool has been collected. The refusal names the
interrupted pool, so the phase cannot proceed as if the results were only late.

#### Every built-in is resumed by the recovery gate

`nox -s workflow_recovery` runs one test over the registry's built-in
workflows. For each it starts a run with a scripted model, stops it after the
first phase, round-trips the saved context through the workflow's codec,
reopens the session from disk and calls a fresh runner's `resume()`, which must
ask for its next model turn in the saved phase of the same run. A new built-in
is picked up from the registry; until its first phase is scripted, the gate
fails and says what to add.

## Built-in workflow path

The built-in `code_plan` workflow provides the most complete implementation:

```text
plan → execute → review → summarize
  └──── rejection/retry loops ────┘
```

The generic `WorkflowRunner` executes `WorkflowPlugin` phase specifications.
The active frame selects the workflow. Registry mappings and the active mode
resolve the base selection when the operator has made no explicit choice.

### `ui_ux_pro_max`

`ui_ux_pro_max` is a native, resumable design-intelligence workflow. It has
specialized discovery, research, synthesis, review, stack adaptation,
experience architecture, implementation, audit, remediation, and acceptance
phases. Broad product work uses the full path; targeted component tasks and
accessibility audits skip design-system generation and unrelated phases. Its
capability map, profile selection, artifacts, phase contracts, and configuration
are documented in the [UI/UX Pro Max workflow guide](ui-ux-pro-max-workflow.md).

```bash
uv run agenthicc workflows run ui_ux_pro_max --intent "Improve the mobile checkout"
```

### `make_book` and its standalone builder

The `make_book` workflow produces a technical PDF and a matching reflowable
EPUB. During its compile phase it exposes
`list_build_book_reference()` and
`read_build_book_reference(start_line, end_line)` so the agent can inspect the
bundled Fit-for-HYROX-derived `build_book.py` reference in manageable chunks.
The reference is guidance only: its Fit-for-HYROX title, chapter list, covers,
and paths must not be copied into a generated book.

The `create_build_book()` tool creates
`<output_dir>/build_book.py` as a normal executable Python program inside the
run's book output directory. The generated builder discovers `front-matter/`,
`chapters/`, and `back-matter/` relative to that directory, invokes Pandoc and
XeLaTeX for at least two PDF passes, invokes Pandoc again for EPUB output, and
can be rerun later without an agent session:

```bash
python3 <output_dir>/build_book.py --out dist/my-book.pdf
# Produces dist/my-book.pdf and dist/my-book.epub
```

It accepts `--out`/`-o` for a custom PDF path and
`--keep-intermediates`/`--keep` for debugging. It uses an 8×11.5-inch page with
0.75-inch margins, so the content width is 6.5 inches and the image/table
target width is 95% of that content width (6.175 inches). It generates the
table of contents from chapter headings with Pandoc's `--toc` option (there is
no agent-authored `contents.md`), applies a maximum media height of 8.05
inches (70% of the page height), and attaches an optional `assets/cover.png`
(or supported JPG variant) when pypdf is available. Before Pandoc runs, Pillow
stages every raster asset at 600 DPI and the target width, preserving its
aspect ratio without modifying the source files. Pillow is required when
raster assets are present; install the optional `agenthicc[book]` extra for
the generated builder dependency. The EPUB uses responsive CSS (`max-width:
100%; height: auto`) so images and tables reflow on reader screens. The
builder writes the paired `.pdf` and `.epub` using the same title, chapter,
asset, and metadata inputs. `mark_book_complete` is verification-only: the agent must call
`create_build_book()` and run the resulting script before the completion gate
will accept the existing PDF and EPUB. Both paths are stored in the workflow
checkpoint and artifact summary.

#### `make_book` writing voice

Generated chapters are written as one continuous conversation with the reader
rather than as detached documentation. A single module,
`agenthicc.workflows.make_book.voice`, owns that voice so no phase carries its
own slightly different copy of a style rule:

| Component | Used by | Purpose |
|---|---|---|
| `PROSE_VOICE` | `chapter`, `front_matter` | The full voice guide the authoring phases follow |
| `PROSE_VOICE_SUMMARY` | the declarative `PhaseSpec` skeleton for `chapter` and `front_matter` | The guide's opening paragraph, so the skeleton and the live prompts cannot drift apart |
| `PROSE_PRESERVATION` | `layout_review`, `final_layout_review`, `compile` | A guard for the phases that edit existing Markdown, so a layout or build fix never flattens the voice |

The guide requires the author to address the reader directly as "you" and
"your" in every section, including technical and analytical ones, without
beginning every sentence with "you" or assuming anything about the reader's
history beyond the stated prerequisites. It also asks for a much higher density
of natural conjunctions, transitions and conversational connectives (drawn from
the expression pools defined in the module, rendered into the prompt rather than
pasted into it), for compound and complex sentences instead of runs of short
disconnected ones, for varied sentence openings, and for paragraphs that
continue the previous paragraph's thought. It names the formal transitions that
are easy to overuse ("Furthermore", "Moreover", "Additionally", "In fact") and
caps them at once or twice per chapter.

Four safeguards keep the result from becoming padded or imprecise: every added
clause must carry an idea, connectives must express a relationship that is
true, hedges are reserved for points the research genuinely leaves open, and
headings, code, equations, tables, captions and citations are excluded from the
voice. The chapter agent also performs a revision pass on its own file before it
calls `confirm_chapter_complete`; `make_book` has no separate proofreading
phase, so that pass is where runs of short sentences and detached stretches are
repaired. The planning, research, asset and index phases do not write prose and
do not receive the guide.

Changing the voice means editing `voice.py`; `tests/unit/test_make_book_voice.py`
checks that every pool entry reaches the prompt, that every writing and editing
phase receives the right component on every retry, and that the older
instructions this voice replaced (such as the ban on "Furthermore" and "Moreover"
and the preference for short, scannable sections) do not return.

#### `make_book` phase handoffs

Every `make_book` phase transition uses the same small model-facing contract:

```python
submit_toc(summary="The plan is ready; the manifest is on disk.")
submit_research(summary="All chapter notes and sources are written.")
confirm_assets_ready(summary="The asset inventory is complete.")
confirm_chapter_complete(summary="This chapter is written and checked.")
confirm_layout_ready(summary="All chapter media and tables fit the page bounds.")
confirm_front_matter_ready(summary="The preface is ready; the builder generates the TOC.")
confirm_back_matter_ready(summary="The index is ready.")
confirm_layout_ready(summary="All final media and tables fit the page bounds.")
mark_book_complete(summary="The builder produced and validated the PDF and EPUB.")
reject_book(summary="The PDF failed validation because …")
```

The short summary is the only transition argument. The agent writes the
artifacts with its ordinary filesystem/tools first; the runner then verifies
existing files and derives paths, counts, inventories, and PDF selection. A
failed gate neither creates an artifact nor advances the phase.

The TOC agent writes its structured plan to the run-scoped `toc.json` path
shown in its prompt before calling `submit_toc`. Research is file-backed under
`<output_dir>/research/`, with one chapter note file per chapter. Chapter
handoffs use the runner-derived `chapters/NN-title-slug.md` path and calculate
word count and Markdown asset references themselves.

The assets phase is intentionally substantial. It must produce at least
`max(6, 3 * chapter_count)` varied supported files—not merely one asset per
chapter—including Mermaid sources/renders and reproducible charts where
appropriate. It must also place at least one raster image from the free
Unsplash service under `assets/unsplash/` and write
`assets/unsplash/manifest.json` with free `unsplash.com` source URLs. Unsplash+
and paid sources are rejected by the gate. The manifest is provenance
metadata; the transition tool does not download or create images.

The ASSETS agent is explicitly instructed to generate every rasterized figure,
chart, photograph, and rendered Mermaid diagram at a minimum of 600 DPI on
both axes. Matplotlib charts should use `savefig(..., dpi=600)` or higher;
Mermaid PNG output should be reopened and exported with Pillow at
`dpi=(600, 600)` or higher. `.mmd` files, chart scripts, and SVG sources are
kept for reproducibility and are resolution-independent themselves; any
rasterized derivative must meet the 600-DPI minimum. This is an authoring
requirement rather than an additional artifact-verification or mutation step
in `confirm_assets_ready`.

Two layout-review phases run around front/back matter. They inspect every
Markdown source that will be compiled, including image references and pipe
tables. Images and diagrams must fit within 6.175 inches of rendered width
(95% of the 6.5-inch content box) and 8.05 inches of page height (70% of the
11.5-inch page); tables use the same width and height budget. The first review lets the agent correct chapter sources, and
the final review catches changes made by front/back matter. Both are
verification-only summary handoffs and reject without mutating files.

`create_build_book()` is different: it is a zero-argument compile utility that
creates `<output_dir>/build_book.py`. It is not a phase transition. The
completion transition remains verification-only and requires that the builder
already exists and that `dist/` contains exactly one existing PDF with a
`%PDF-` header plus exactly one valid EPUB with the same filename stem.
Transition receipts store compact metadata and canonical paths so
checkpoint/resume preserves progress without copying provider memory or large
research bodies.

When `code_plan` reaches its human plan review, the dialog offers
`Approve and run in Safe mode` and `Approve and run in Yolo mode`. The selected mode is carried into the
execute phase and is preserved in phase metadata for resume; Safe retains
per-action approval prompts, while Yolo runs the approved execution without
those prompts. Design reviews for `create_workflow` offer `Approve`,
`Keep planning` and `Reject, with feedback`; Tab adds a note to any choice.

In the interactive input panel, type `/workflow` and press Space to switch the
command picker to live workflow-name completion. The suggestions come from the
current built-in, user, and project workflow registry; selecting one inserts the
executable `/workflow <name>` command without submitting it.

For the state machine, phase-local transition tools, retry boundaries, and
extension pattern, see the [`code_plan` structure reference](../reference/code-plan.md).

### `goal_flow`: adding work discovered during implementation

`goal_flow` is a tool-gated clarify → decide → implement/verify → summarize
workflow. It keeps the ordered goal list in the typed `GoalContext` and uses a
stable opaque `goal_id` for each record. The numeric `goal_index` shown in
prompts and the TUI is only a derived position; inserting a record cannot
reattach an existing attempt, file list, or verification result to another
goal.

During `IMPLEMENT_GOAL` or `VERIFY_GOAL`, the agent has two additional
control-capability tools:

```python
append_goal(goal: str)
insert_goal(index: int, goal: str)
```

`append_goal` adds one pending goal at the end. `insert_goal` uses a zero-based
position in the list as it exists before the call; positions `0` through
`len(goals)` are valid, including inserting before the current active goal or
at the end. Both operations preserve the active goal and phase. They are not
handoffs: after a successful mutation the agent must continue the current
goal and later call `goal_implemented(...)` or `verify_goal(...)` as usual.

The runner trims and validates goal text, rejects empty/oversized values and
invalid indices, creates a new ID even for duplicate text, increments the
`goal_list_revision`, and records a compact mutation receipt. The checkpoint
is written before a success result is returned. A validation or checkpoint
failure returns a bounded structured error and leaves both the live context
and the previous checkpoint unchanged.

After a goal is verified, the scheduler selects the first `pending` record in
the current order and skips every `verified` record. Therefore a prerequisite
inserted before an already completed goal is processed, but the completed goal
is not replayed. `complete_workflow` also rejects a premature success while
any record is pending or active.

Dynamic goal state is part of the existing workflow checkpoint, not a second
conversation or memory store. The checkpoint includes the run and session
identity, active goal ID, stable records, list revision, and a bounded receipt
window. `--continue`, `--resume`, and TUI recovery rehydrate that context and
reuse the same `SessionConversation`; legacy checkpoints containing only
parallel goal arrays are migrated to deterministic legacy IDs at their saved
cursor. A malformed or ambiguous cursor is reported as a recovery error and
never restarted at the initial clarification phase. The stable cache contract
contains only the fixed mutation policy and schemas; the current list and
evidence remain dynamic context.

#### Dynamic-goal notices in the TUI

After a successful append or insert, the scroll appender renders the durable
`goal_list_mutated` event as a presentation-only plan update:

```text
◆ Plan updated · goal 8 of 13, inserted
  └ the current goal continues
```

The workflow API continues to use a zero-based `insert_goal(index=...)`
argument. The notice converts that internal index to a one-based position for
readability and does not expose the opaque goal ID or full goal text. Appends
are labelled as additions to the end of the plan. A mutation is not a handoff:
the active goal and phase remain unchanged, and the continuation line makes
that explicit.

The notice is derived from the event only after the checkpoint succeeds. It is
not a second workflow state store, and replaying a journal event does not
create another mutation. Invalid or legacy numeric metadata is rendered with a
bounded generic message rather than being displayed as raw implementation
values. The tool result remains available to the model, while the appender
uses one polished human-facing mutation notice.

## Command lifecycle gates

Declare command intent in a phase when a build or development server is part
of the workflow contract:

```python
PhaseSpec(
    name="build",
    terminal_wait_policy="foreground",
    command_lifecycle="oneshot",
    require_successful_commands=True,
)

PhaseSpec(
    name="preview",
    terminal_wait_policy="background",
    command_lifecycle="service",
    require_readiness=True,
)
```

The runner receives structured command outcomes from the shared execution
layer. A non-zero exit, timeout, cancellation, spawn failure, rejection, or
orphaned handle prevents `next` from being followed. Service phases retain the
owned terminal handle and readiness evidence in phase metadata; `running` is
not treated as a completed finite command. User-defined workflow validation
rejects invalid lifecycle/policy combinations before activation.

## Create a workflow from the input panel

The built-in `create_workflow` authoring workflow turns a natural-language
request into a project-local workflow package:

```text
/workflow call create_workflow Create a workflow that summarizes release evidence.
```

The command runs the authoring workflow for one intent and returns to the
current selection. The agent can also request it with `enter_workflow`.
`create_workflow` uses the state-machine pattern from `code_plan`.

- an **outer loop** in `CreateWorkflowRunner.run()` that evolves
  `CreateWorkflowState` and nothing else;
- an **inner loop** in each phase method that runs agent turns until that
  phase's transition tool fires;
- **transitions only via tool calls** — assistant prose is never parsed for a
  handoff signal, so a turn that ends without a tool call is simply retried;
- a **typed context**, `CreateWorkflowContext`, that records the artefact each
  phase produced as a `PhaseArtifact`.

Every workflow turn receives a `[PHASE TRANSITION TOOLS]` prompt block. It names
the control tools actually available in that phase and states that only a
successful call can change phase; words such as “done” are never a handoff.
Built-in workflows receive this through their shared runner, including the
`CodePlanRunner` subclasses. A custom transition callable should use
`@tool_control`, so its own name is discovered and included automatically. A
declarative phase with no control tool is told that its declared graph is applied
by the generic runner after the turn.

### Phase graph

| Phase | Mode | Required handoff | On success | On rejection |
| --- | --- | --- | --- | --- |
| `design` | read-only | build the phase plan, then `finalize_design(summary, workflow_name)` | `generate` | retry `design` |
| `generate` | current mode | write the package, then `mark_generation_complete(summary)` | `validate` | — |
| `validate` | read-only | `approve_workflow(summary)` or `reject_workflow(reason)` | `summarize` | `generate` |
| `summarize` | read-only | — (single turn) | complete | — |

`design` may also call `exit_create_workflow(suggestion)` when the request is not
actually about authoring a workflow; the run then ends in the `EXITED` terminal
state without writing anything. Terminal states are `COMPLETE`, `EXITED`, and
`FAILED`.

### The phase plan

The design is not one prose string. The design phase builds a structured
**phase plan** with tools, in the style of `goal_flow`'s receipts, and the plan
lives on the run's context, so it is in every checkpoint and an interrupted
design resumes with the phases already agreed.

| Tool | Effect |
| --- | --- |
| `add_phase(name, objective, role, mode, max_turns, after, gate, notes)` | Create a phase; the first phase is the start phase |
| `update_phase(name, ...)` | Change the fields you pass; the others keep their value |
| `remove_phase(name, reason)` | Delete a phase and the transitions that led to it |
| `set_transition(phase, outcome, target)` | Add an outcome of a phase, or change where it leads |
| `remove_transition(phase, outcome)` | Delete one outcome |
| `show_phase_plan()` | Read the plan and the defects that block `finalize_design` |
| `finalize_design(summary, workflow_name)` | Accept the plan; `summary` is the prose design |

Every edit commits a receipt with a new revision, and a refused edit returns
`ok: false` with the `error` and a `fix`. `finalize_design` is refused while the
plan has an unknown transition target, no start phase, an unreachable phase or
no ending phase (every phase has a transition), and its result names each
defect. The finished plan is rendered into the design the generation and
validation prompts carry, with the file each phase will live in,
`phases/<name>.py`.

After generation, validation compares the plugin's phases with the plan and
reports each difference as a warning that names the phase, in the `plan`
category: a planned phase with no `PhaseSpec`, a `PhaseSpec` that is not in the
plan, a different order, a `next`, `on_reject` or `on_error` edge the plan gives that
phase no transition for, a role (`agent_type`), mode (`mode_override`) or
`max_turns` that differs from the plan (a plan role of `auto` and an empty mode
leave the plugin free), and a phase designed with a runner-owned gate whose
`phases/<name>.py` defines no `gate`. The plan may name more outcomes than the
plugin declares edges, because a custom runner routes tool outcomes in code. A
checkpoint written after the design phase without a plan is refused when it is
restored: start a new run.

Editing a *published* workflow's plan is not offered yet; a change is a new
`create_workflow` run.

### Editable work plans for generated workflows

A generated workflow whose phase should run once per unit of work in a list the
executing agent may edit, as `goal_flow` does with its goals, opts in to
`agenthicc.workflows.phase_plan` instead of hand-writing the mechanism.
`create_workflow` teaches it through `describe_work_plan_helper()`.

A `WorkPlan` is an ordered list of work units with stable ids (`u1`, `u2`).
`make_work_plan_tools(plan)` returns `append_unit(text)`,
`insert_unit(index, text)`, `postpone_unit(unit_id, reason)`,
`bring_forward_unit(unit_id, reason)`, `skip_unit(unit_id, reason)` and
`delete_unit(unit_id, reason)`. Each mutation commits a receipt with a new
revision. Deletion is logical, and a skipped unit is never recorded as
verified. The plan is bounded (1,000 units, 4,096 characters of text, 2,048 of
reason, 128 receipts) and rejects, never truncates. It round-trips through
`to_payload()` and `from_payload()` for the checkpoint, and `render()` is for the
dynamic prompt region so an edit does not invalidate the prompt cache. The
runner owns `next_unit()`, `start(unit_id)` and `complete(unit_id, evidence)`.

Every unit runs the same phase code: no tool defines a prompt, a tool, a
capability or a new kind of phase. `goal_flow` keeps its own implementation and
is not a client of the helper.

### Record the design

`finalize_design` records the package name, the phase plan, and runner design in
the run's context. Safe mode brokers model entry before the workflow starts.
When generation would replace a package outside the authored manifest, the
runner asks for approval before touching it.

Rejected transitions always return a structured failure containing `ok: false`,
an `error`, a human-readable `message`, and a concrete `fix` naming the tool to
call again. Invalid workflow names, empty designs, empty summaries, missing
paths, and approval-service errors all take that path and keep the phase active.

### The generated workflow ships its own runner

`create_workflow` asks for a workflow that contains its own state-machine runner,
not just a declarative `PhaseSpec` graph. That is the shape of `code_plan` and
`create_workflow` themselves, and it is the only shape that can express retries,
conditional routing, loops, accumulated context, or phase-local transition tools.

The design phase must state, and the generate phase must write:

1. a typed `State(Enum)` with every non-terminal and terminal state, and an
   `is_terminal` property;
2. a typed `@dataclass` context carrying the intent, each phase's output, and the
   failure reason;
3. one bounded async method per non-terminal state, returning the next state.
   The method only delegates to its phase module;
4. `run(intent)` building the context and driving
   `while not state.is_terminal` + `match state`;
5. `resume(context)` re-entering the same dispatch path;
6. one `make_tools(event, data)` factory per phase, in that phase's module, whose
   `@tool()` closures set an `asyncio.Event`, checked after the turn returns —
   never parsing the agent's prose. Import `tool` from
   `lauren_ai._tools` and the bare `tool_control` decorator from
   `agenthicc.tools.capabilities`; put `@tool_control` above `@tool()` on every
   transition callable, name them in the phase prompt, and state that only a
   successful call changes phase. Never write `@tool_control()`;
7. `build_runner()` on the plugin returning that runner.

### One module per phase

A generated workflow is a package, and `create_workflow` asks for each phase in
a module of its own. `runner.py` stays the entry point, because the loader, the
manifest check and the checkpoint machinery all look for it there, and stays
small:

```text
.agenthicc/workflows/<name>/
├── runner.py          # entry point: plugin class, PhaseSpecs, runner class
│                      # with run(), resume() and the dispatch loop only
├── state.py           # state enum, context dataclass, checkpoint codec
├── contract.py        # CACHE_CONTRACT and other stable text
├── phases/
│   ├── __init__.py    # a docstring; an empty file fails validation
│   └── <phase>.py     # one per phase: PROMPT, make_tools(), gate(), run()
└── <domain>/          # workflow-specific logic
```

A phase module exports a fixed, small interface:

| Name | What |
| --- | --- |
| `PROMPT` | the phase's prompt text. The `PhaseSpec` declares the same object as `system_prompt_override`, so the declared prompt is the prompt sent |
| `make_tools(event, data)` | its transition tools. A phase that ends without a tool call has none |
| `run(runner, ctx, memory)` | the phase: calls `runner.run_phase(...)`, checks the event, returns the next state |
| `gate(runner, ctx)` | optional: the runner-owned check of this phase's result, run after the transition tool and before the state advances |

The runner's per-state method is a delegation
(`return await plan.run(self, ctx, memory)`), so the `while`/`match` driver,
`resume()` and the checkpoint boundary stay in one place. A phase module
receives the runner as an argument and imports `state.py` and `contract.py`,
never `runner.py`; `runner.py` imports the phase modules. That direction keeps
the package free of import cycles.

The design and generation prompts state this layout, `describe_runner_pattern()`
returns it as `package_layout` and `phase_module_interface`, and
`show_workflow_template()` returns a working package laid out this way.
Validation checks the layout on every run and reports what it finds as warnings
only; see [Layout warnings](#layout-warnings).

A workflow with a gate that several phases share can keep it in a module of its
own, such as `gates.py`. A hand-written workflow, or one published before this
layout was asked for, that keeps everything in `runner.py` loads and runs as
before; validating it adds layout warnings to its report and nothing else.

Each generated phase-transition tool must expose exactly one required
provider-facing argument, `summary: str`. Select its outcome in the tool's
closure and have the tool directly return
`record_phase_transition(event, data, outcome="fixed_outcome", summary=summary)`.
The shared helper trims the summary, rejects empty text, stores at most 4,000
characters, and only then signals the event. Transition tools are record-only:
they must not inspect files, validate artifacts, or decide whether the phase work
is correct. Perform verification as ordinary phase work, in a separate verifier
phase, or in an explicit runner-owned gate. This contract is for generated
workflow packages; it does not replace `create_workflow`'s built-in approval,
deterministic package validation, smoke test, or publication safeguards.

The framework owns error disposition. Generated runners should attach their
typed context to `config.workflow_handle` before the first provider/tool call,
let ordinary exceptions escape to the common failure finalizer, and never mark
an ordinary failed phase complete or write a terminal failed checkpoint in
place of a recoverable error pause. Setup failures without typed context are
saved as diagnostic-only records.

`describe_runner_pattern()` returns this checklist to the agent. It explicitly
requires every ordinary exception to reach the framework finalizer: generated
runners must not convert exceptions into rejected phase output, successful
completion, terminal failure, or a fresh `INIT` run. The exception's
`failure_kind` is for diagnostics only; a valid typed context remains resumable
regardless of whether the failure was a provider, tool, timeout, validation, or
unknown extension error. Checkpoint/storage failures are the only exception to
the resumable outcome, because there is no durable state from which to resume.

`describe_transition_tool_pattern()` returns the canonical handoff-tool
import/decorator contract, while `show_workflow_template()` returns a complete
working package to adapt: its `files` map each package-relative path to its
source, and `write_order` lists them in the order to write them.
`show_example_workflow()` returns only the runner-less
declarative fallback. The generated runner subclasses
`CodePlanRunner` for the session wiring and its public
`run_phase(intent=, text=, system_prompt=, mode=, max_turns=, shared_memory=, tools=)`
helper — `tools` is how a custom phase injects its own transition tools — and never
calls `super().run()`, which would execute code_plan's own phases. Validation
warns when a multi-phase workflow inherits `build_runner()` instead, and errors
when the runner it ships is abstract or missing `run`/`resume`.

A purely declarative graph is still correct when every phase really is one
unconditional agent turn.

### Cache-stable workflow turns

Workflow runners use a shared prompt contract when `[execution].prompt_cache`
is enabled. The contract keeps the workflow's immutable policy and deterministic
tool schemas in the stable prefix, while phase instructions, artifacts,
validation reports, questions, answers, and rolling summaries are rendered as
append-only dynamic context. A custom runner should preserve that boundary by
passing its literal policy separately:

```python
await self.run_phase(
    intent=intent,
    text=artifact_and_phase_state,
    system_prompt="Review the current artifact and report blockers.",
    stable_system_prompt=CACHE_CONTRACT,
    mode="Safe",
    max_turns=8,
    shared_memory=context.shared_memory,
    tools=phase_tools,
)
```

Stable tools are ordered before phase-local tools after capability and approval
filtering. Generated workflows must use `CodePlanRunner.run_phase()` (or the
shared `build_workflow_prompt_contract()` helper), must not insert messages into
shared history, and must declare a literal `CACHE_CONTRACT`. The contract also
instructs agents to use the existing `ask_user` tool for missing or ambiguous
requirements and to wait for answers instead of guessing. The
`describe_prompt_cache_contract` and `show_workflow_template` inspection tools
expose these rules during authoring (a generated workflow declares
`CACHE_CONTRACT` in `contract.py`, and each phase module imports it), and the
generation phase's
`validate_workflow_cache_contract()` checks the written package against them;
strict validation rejects a generated custom runner that omits them.
The built-in `create_tools` runner also passes one immutable contract to
every analyze, generate, validate, and finalize turn, keeping its tool plan,
generated source path, validation report, and retry state in dynamic context.
The same boundary is used by every built-in workflow, including `code_plan`,
`create_workflow`, `site_imitate`, `create_tools`, and `make_book`.

The runtime records only redacted contract fingerprints and cache epochs in the
conversation journal and workflow checkpoint. A phase change does not change
the stable epoch. A provider/model/profile change, a stable tool or policy
change, provider TTL expiry, or history compaction can legitimately invalidate
reuse and is reported separately. Anthropic uses explicit cache controls when
available; OpenAI-compatible providers rely on stable-prefix reuse; providers
without a supported cache contract use the compatibility path without claiming
a cache hit.

The built-in `code_plan` runner supplies its immutable workflow policy to the
stable prefix by default, and `create_workflow` does the same for its authoring,
checkpoint, and question-asking policy. The latter also retains a redacted
`cache_diagnostic` in its phase context and checkpoint (contract version,
regions, fingerprints, and provider capability only). The diagnostic contains
no prompt text, conversation content, secrets, or tool arguments.

### Generation writes directly to the canonical package under a pending marker

`generate` keeps the active session mode. Safe applies its normal write
approvals. Plan blocks authoring writes. The scoped writers use the
runner-derived canonical directory
`.agenthicc/workflows/<name>/`. The agent writes the package's modules there
from the first write, `runner.py` last, then calls
`mark_generation_complete(summary)`; the runner does not accept an agent-selected
path. It records an exact package manifest containing relative paths, byte/line
counts, and SHA-256 hashes. Repair cycles retain the same run-owned package so
the generator can inspect and edit the rejected candidate in place; they still
reject symlinks, traversal, undeclared files, stale siblings, and manifest
changes.

The generation phase's file tools all address the package by relative path:

| Tool | Does |
| --- | --- |
| `make_directory(path)` | creates a subdirectory |
| `write_file(path, content)` | writes a whole file atomically |
| `append_file(path, content)` | appends to an existing file; the fallback for one definition too long for a single call |
| `read_file(path)` | reads a file |
| `list_files()` | lists every authored file with its size in bytes |
| `replace_in_file(path, old, new, replace_all=false)` | replaces exact text in a file; the text must occur once unless `replace_all` is true |
| `delete_file(path)` | deletes a file that is no longer needed; `runner.py`, the entry point, cannot be deleted |

A repair therefore changes the part of a file that is wrong instead of
rewriting the file, and a module made obsolete by a redesign is deleted rather
than published. Every tool that takes a path refuses an absolute path, a `..`
component, a symlink and the runner's own marker, and the file tools also
refuse a suffix outside the package's allowed set. All of them, `list_files()`
included, are refused once the run stops owning the package.

`validate_workflow_cache_contract()` is the generation phase's self-check. It
takes no argument, because the runner owns the target, and runs the
deterministic package validation described below on the pending package, in
the same sandbox. It imports the candidate, so it is execute-gated: Safe asks
for approval.

Before exposing any writer, the runner claims the canonical package with a
run-owned pending marker. The normal workflow registry checks for that marker
before trust checks or imports, so even an existing trusted workflow being
replaced remains undiscoverable while generation or validation is in progress.
Validation and the bounded fake-runtime smoke harness receive an explicit path
to that exact pending package; this does not make it visible to `/workflows
reload` or weaken normal loader checks.

The runner preserves an existing package and its trust records in a
run-bound backup. Authored updates recheck the installed digest and keep the
previous version for rollback. Other replacements require explicit approval.
After validation, smoke, and the validation vote, the runner seals the exact
package and hands it to the session. The session applies the publication
policy, records digest-bound trust for the approved Python bytes, and reloads
before resuming the parent.

A paused run keeps its package pending. Resume the same checkpoint or use
`/workflow return --abandon` for a called workflow. For a saved run, use
`/workflow reset <run-id>` to restore the approved original or discard a
first-generation candidate. Exhausting the repair budget also restores or
discards the candidate.

A whole workflow does not fit in one tool call under a small completion ceiling
— the truncated call is discarded and nothing reaches disk — and one large file
costs its whole length to repair. The generate prompt therefore asks for small,
whole modules, one `write_file` call each, in this order: `state.py`,
`contract.py`, `phases/__init__.py`, one phase module at a time, any
workflow-specific modules, and `runner.py` last. `write_file` creates the
directories its path needs. After an interrupted generation the files on disk
are whole modules, not a prefix of one, and the retry reminder tells the agent
to call `list_files()` and write the next missing module rather than write the
finished ones again. A module that does not fit in one call is split in two;
`append_file` remains for a single definition that is itself too long. See
`[execution].max_output_tokens` in the
[configuration guide](configuration.md#execution) for the ceiling itself.

### Validation is deterministic first, agent second

Before asking the agent for a verdict, the runner checks the generated source
and inspects the package against the `WorkflowPlugin` contract in a subprocess.
`validate_workflow_file` reports:

- refusal, without importing, for a path outside the workspace root, a missing
  file, a directory without `runner.py`, a non-`.py` legacy file or
  underscore-prefixed entry, or an empty Python source file;
- syntax errors with a line number, and import failures with the exception type
  and message;
- a missing `WorkflowPlugin` subclass, a name that does not match the approved
  design, a reserved builtin name, an empty description, non-list
  `mode_bindings`, or a `build_params({})` that raises or returns the wrong type;
- phase-graph faults: duplicate or empty phase names, non-`PhaseSpec` entries,
  `max_turns` below 1, and `next` / `on_reject` / `on_error` edges that do not
  resolve.
- missing dependencies and runtime import errors from the isolated workflow
  loader. Bubblewrap gives the subprocess a read-only workspace and private
  network namespace and bounds its runtime and output. When Bubblewrap is
  unavailable, validation uses AST checks and reports `static_only`;
- missing custom-runner checkpoint codecs, unsafe resume/error handling, direct
  instruction-file reads, cache-contract violations, and invalid transition
  decorator order or handoff-helper contracts;

Validation has one mode and it advises (PRD-276): every check always runs, and
a finding is a warning. Only a package that cannot be loaded fails: no
`runner.py`, a syntax error, a symlink or a path outside the project, an import
that raises, no plugin of the approved name, a runner the smoke run cannot
construct, or a custom runner whose checkpoint codec does not round-trip its
context. The other findings above (phase-graph faults, resume and error
handling, cache contract, transition tools, unreachable phases, unknown
`agent_type` or `output_schema` values, a filename that differs from the
workflow name) are warnings. The report's `result` is `PASS`, `WARNING` or
`FAIL`.

That report is injected into the validating agent's prompt as evidence. The agent
still has to call `approve_workflow` or `reject_workflow` — the transition is
always a tool call — but **an approval is overridden when the package is
unloadable**, and the run loops back to `generate` with the concrete errors
attached. Warnings do not block approval: the agent reads them and decides. The
ones it approved over are recorded as `accepted_warnings` in the publication
receipt and listed in the summary the user reads.

#### Layout warnings

Every validation also compares the package with the
[one-module-per-phase layout](#one-module-per-phase). There is one mode and no
setting turns the check on or off. Its findings are warnings, each prefixed
`layout:`, and the report's `layout` category is only ever `pass` or `warning`:
a layout finding cannot fail validation, override an approval, block
publication or send the author back to `generate`.

| Condition | The warning names |
| --- | --- |
| A phase declared in the plugin's `phases` has no module of its own, or its module defines no `run(runner, ctx, memory)` | the phase and the file expected, `phases/<phase>.py` |
| `runner.py` writes out phase prompts, or defines transition-tool factories or gates | the definitions to move |
| `runner.py` is over 600 lines, or any other file is over 800 | the file and its three largest definitions |

The first two conditions apply to a package that ships its own runner. A
declarative workflow, whose phases the generic runner drives, and a single-file
workflow (`<name>.py`) have no per-phase code to move and are checked for file
size only. `runner.py` must still exist: that is the entry-point rule above and
stays an error, not a layout finding.

The validating agent reads the warnings with the rest of the report. It may
approve a package that has them, and its prompt asks it to name the ones it
accepted in its summary. The generation phase sees the same warnings from
`validate_workflow_cache_contract()` and can act on them while the files are
small. The checks read source text only (`create_workflow/layout.py`), so they
also run when Bubblewrap is unavailable and validation is `static_only`.

Runtime startup failures are also surfaced in the TUI. This covers errors that
occur before `run_phase()` opens an agent turn, such as a lazy phase-tool
factory import failure: the exception is rendered, the workflow run is marked
failed, and its handle is discarded rather than leaving the session apparently
idle with a running workflow indicator.

### Budgets

`[execution].authoring_max_generation_attempts` limits the attempts to
complete each phase, and `[execution].authoring_max_phase_turns` limits the
model calls per attempt. Both default to 20 and have a minimum of one.

`[workflows.authoring].max_repair_cycles` separately limits repair after a
rejected validation or an edit that invalidates an approval. It defaults
to three. The checkpoint stores the limit and the cycles already spent,
so resuming preserves the budget. When the next repair would exceed the
limit, the run ends with the last validation report.

The shared authoring verdict requires a clean deterministic report and
an approval tied to the validated digest. Editing those bytes clears that
approval and sends the updated candidate through validation again.

### Shared context and tools

The session's `ShortTermMemory` is shared by all four phases, so the generating
agent already has the design in context and can also see prior direct or
workflow conversation subject to compaction. Each phase has an explicit
tool set, and a phase's agent can call only the tools in it:

| Phase | Its agent can call |
| --- | --- |
| design | the reference tools below, the five agenthicc documentation and source tools, the two session tools, the six phase-plan tools, `finalize_design` and `exit_create_workflow`, the session's project and MCP tools that the mode allows, and the memory tools |
| generate | the reference tools, the documentation and source tools, the two session tools, the package-scoped file tools, `validate_workflow_cache_contract` and `mark_generation_complete` |
| validate | `read_file` on the pending package, `approve_workflow` and `reject_workflow` |
| summarize | nothing |

Each phase's prompt names the tools in its row and no others. The prompt and
the tool list each have one definition
(`create_workflow/prompts.py` and `create_workflow/toolsets.py`), the plugin's
declared `system_prompt_override` is the string the runner sends, and a test
compares the two for every phase.

The reference tools are read-only and their content is read live from the
running code, so the guidance cannot drift from the API. No two of them return
the same payload.

| Tool | Returns |
| --- | --- |
| `describe_phasespec()` | every `PhaseSpec` field with its type, default, and purpose |
| `list_tool_capabilities()` | every `ToolCapability` value with a description |
| `list_agent_roles()` | every `PhaseRole` usable as `agent_type`, with its default capabilities |
| `describe_cloakbrowser_tools()` | the optional CloakBrowser backend, live tool names, defaults, and security boundary |
| `describe_playwright_tools()` | the optional Playwright backend, live tool names, defaults, and security boundary |
| `describe_runner_pattern()` | the custom-runner checklist, the package layout and phase-module interface, and when a runner is required |
| `describe_phase_lifecycle()` | the phase annotation fields and the entry, boundary, failure and resume ordering |
| `show_phase_lifecycle_template()` | a minimal publish-and-checkpoint implementation for a custom runner |
| `describe_transition_tool_pattern()` | the canonical import/decorator contract for phase handoff tools |
| `describe_prompt_cache_contract()` | stable/dynamic prompt regions, cache policy, and invalidation ownership |
| `show_workflow_template()` | the complete, cache-stable custom-runner workflow package to adapt, one module per phase (`files`, `write_order`), and the required `run_phase()` call |
| `show_example_workflow()` | the declarative fallback: a known-valid workflow that ships no runner |

Each authoring turn also receives a bounded, redacted effective-session
snapshot: the available tool schemas and capabilities, phase/mode decisions,
workspace, cache, checkpoint, browser, and MCP status. The snapshot is
fingerprinted and cached; secrets, headers, prompt contents, and tool
arguments are excluded. In the design and generation phases,
`describe_authoring_session()` returns the snapshot and
`explain_authoring_tool_access(name)` explains an individual availability
decision.

The reference and session tools are available in Plan mode. Generated
workflows that need a human gate declare `interactive=True` in their
invocation metadata. Optional browser and MCP health is reported as
unavailable or unprobed when a declared fallback applies. The design and
generation phases can also read the installed agenthicc source and
documentation with `list_agenthicc_docs`, `read_agenthicc_doc`,
`search_agenthicc_docs`, `inspect_agenthicc_source` and
`search_agenthicc_source` — see the [tools guide](tools.md). The validation and
summary phases cannot.

### Activate the generated workflow

The default policy loads the workflow before the parent receives the result.
If the package opts in to model entry, the agent can call it in that same
session. The operator can also select it for a later request.

```text
/workflow release_evidence
Summarize this release's verification results.
```

For `stage_only`, run `/authored approve <run-id>` to trust and load the
candidate or `/authored reject <run-id>` to discard it.

The active session keeps the conversation ID and provider memory while the
generated workflow is selected. Built-in and generic workflow contexts can be
checkpointed; `create_workflow` resumes its typed outer-loop state rather than
silently restarting DESIGN. This includes generated custom workflows that
pass codec validation and re-enter their saved dispatch loop; a generated
`resume()` that calls `run(intent)` is rejected. Use `/workflow resume` to
continue a paused or interrupted run. `/workflow reset` returns subsequent
turns to the active mode's default workflow; use `/workflow reset <run-id>`
when an unattached saved run also needs an auditable discarded record.

Usage accounting is inherited in the same way. The session supplies one
`UsageLedger` through `WorkflowConfig`; the standard `_run_agent_turn()` phase
boundary forwards it to `code_plan`, `create_workflow`, and generated custom
runners. Their calls, retries, subagents, and compaction are therefore included
in the same session total without custom token code. A plugin that bypasses the
standard turn boundary must explicitly use `UsageLedger` and preserve the
session `conversation_id`, or its provider calls are outside the automatic
workflow accounting contract.

### Delegating execution work

The session-wide `spawn_subagents` tool accepts the same `executor` role name
used by workflow phases. It is a write-capable, build-capable worker: its
available command and filesystem tools are still intersected with the parent
session's active mode and capability gate, so the role does not bypass Safe or
Yolo policy. Use it for tasks such as compiling a generated book or running a
build; use `implementer` for a narrower file-only change.

Subagent timeouts and worker failures are returned as failed results. A partial
pool is never reported as `ok: true` and is not placed in the resume cache;
the parent agent can retry only the failed task or complete it directly. The
`spawn_subagents` call accepts `timeout_s` in seconds for the worker wall-clock
deadline and is optional; for example `spawn_subagents(tasks=[...],
timeout_s=7200)`. Without it each worker runs under its role's own
`SubagentTypeSpec.max_turn_time_s` (one hour for a role that declares none),
which is also what direct `SubagentWorker` users get.

### Collect a phase's subagent results

Supported interactive phases can do independent work while their subagents
run. The session routes questions and worker-finished notices to the phase
invocation that started the pool. When the phase yields, it waits without
making provider calls. A phase can resume on a notice or queued input.
After an operator pause, use `/workflow resume`.

A hosted interactive session can detach while a phase runs or waits for its
workers. The same phase invocation continues in the background. Its existing
checkpoint, collection receipts, and transition rules still govern when the
workflow can advance.

Call `collect_subagent_results` for each terminal pool. If a transition shares
a batch with spawn or collection, it returns `subagents_pending`. Submit the
transition in a later batch after collection commits. The phase still checks
its normal approvals and artifacts, including the notes required by
`make_book` Research. Parallel phases sharing provider memory, headless and
service runs, and custom runners without the continuation boundary use
foreground spawning.

### Subagent policy inheritance and communication

Each worker receives a frozen `SubagentExecutionPolicy` snapshot captured at
the parent turn's spawn boundary. It inherits the effective Safe, Plan, or
Yolo mode, blocked and approval-required capabilities, the parent's visible
tool ceiling, workspace scope, and stable prompt suffix. The role allow-list
can narrow that ceiling but cannot broaden it. Workers use isolated reactive
state and short-term memory; they do not receive the parent's transcript or
hidden reasoning. Safe approvals continue through the session approval service,
while Plan remains hard-blocked for side effects.

`AgentMessageBroker` provides the only cross-worker communication path. It is
created per pool and session, validates sender/recipient membership, bounds
payloads and mailbox depth, and journals lifecycle transitions. A worker's message
to a worker of a related pool is delivered into that pool's broker by the pool
directory. Workers can send bounded findings, ask the main agent or a same-pool
peer for clarification, message a peer of a related pool, and poll parent
instructions. The parent can answer a pending question,
deliver an instruction, and collect a pool that returned
`status="awaiting_clarification"`. The parent provider is never recursively
re-entered while a tool call is active: the answer and collection are later,
correlated tool calls against the session-owned continuation handle.

Messages are untrusted context and cannot change mode, approval, workspace,
visible tools, or recipient. Large research or implementation artifacts must
use the authorized filesystem/artifact tools and pass a bounded reference.
Durable message records can be folded by `ConversationJournal` and replayed
idempotently; missing workers produce an explicit orphaned question rather
than an indefinite wait. See [the subagent guide](subagents.md) for the
envelope and state-machine details.

### Checkpointing a custom runner

#### Phase annotations and completed-boundary checkpoints

`PhaseSpec` is the stable graph declaration; it is not itself the live cursor.
Every stateful runner should derive its phase index and total from that
declaration and project the actual execution state through the shared helpers:

```python
from agenthicc.workflows.phase_lifecycle import (
    PhaseAnnotation,
    checkpoint_phase_boundary,
    publish_phase_annotation,
)

publish_phase_annotation(
    config,
    PhaseAnnotation(
        workflow_name=self.workflow_name,
        phase_name=phase_name,
        phase_index=phase_index,
        total_phases=len(phase_names),
        run_id=context.run_id,
        intent=context.intent,
        model_id=effective_model,
        phase_iteration=context.phase_iteration,
        phase_attempt=context.phase_attempts.get(phase_name, 0),
        plan_version="my-workflow.v1",
    ),
    context,
)
```

The annotation updates both `AppState.update_workflow_phase()` (the TUI
projection) and `WorkflowRunHandle.update_phase()` (the phase-entry recovery
cursor). It is dynamic runtime state and must not be interpolated into the
cache-stable system prompt.

After a transition tool succeeds, the runner commits the next typed state and
phase output, then calls `checkpoint_phase_boundary()` before publishing or
invoking the next phase. This is a completed-boundary checkpoint, not merely a
phase-entry checkpoint. It is required for ordinary transitions, retries,
rejections, loops, and terminal outcomes. `PhaseBoundaryError` must reach the
framework failure finalizer; a UI update is never proof that persistence
succeeded, and the next provider turn must not start after a checkpoint error.

On resume, reconcile the checkpoint, verified phase receipts, and workflow
journal before constructing a phase prompt or asking the user how to recover.
The valid durable cursor and verified contiguous receipts outrank transcript
summaries. A summary can be retained as dynamic context, but it cannot make a
completed `INIT` phase run again when receipts prove that the next phase is
already active. The shared `reconcile_phase_cursor()` helper is pure and
idempotent; workflow-specific evidence stores supply the verified receipt
names. When no durable evidence exists, record the safe first-phase fallback
explicitly rather than presenting it as successful recovery.

Completed boundaries are appended to the same session journal through
`ConversationJournal.workflow_phase_boundary()` only after the workflow
checkpoint is saved. `fold_workflow_phase_boundaries()` is an auxiliary,
run-scoped index; it never replaces the checkpoint or duplicates the
conversation. Journal write failure is logged as degraded diagnostics after
the primary checkpoint has already made the transition safe.

`create_workflow` exposes `describe_phase_lifecycle()` and
`show_phase_lifecycle_template()` to authoring agents. New generated custom
runners are statically validated and smoke-tested for this annotation,
boundary, resume, and failure contract before publication.

#### Profile-aware checkpoint topology

`current_phase` is the semantic cursor; `phase_index` is only its position in
the active graph for this run. A workflow that executes every declared
`PhaseSpec` can use the inherited topology resolver. A workflow that filters,
skips, generates, or reorders phases must persist its selector/profile and
plan version in its typed context and implement the same resolver contract:

```python
from agenthicc.workflows.checkpoint import topology_from_phase_specs

@classmethod
def resolve_checkpoint_topology(cls, context_payload):
    fields = context_payload.get("fields", context_payload)
    selected = tuple(fields.get("active_phase_names", cls.phase_names()))
    phases = tuple(spec for spec in cls.phases if spec.name in selected)
    return topology_from_phase_specs(
        cls.name,
        phases,
        topology_version="my-workflow.v1",
        profile=str(fields.get("profile", "default")),
    )
```

`WorkflowCheckpoint` stores the resolved topology version, fingerprint,
profile, and ordered phase names. The workflow handle derives the index from
that topology at phase entry, boundary, and failure; the lifecycle journal
uses the same derived value. Recovery restores the typed context first,
resolves the active graph without calling the provider, and then checks the
phase name/index pair against that graph. It never compares a profile-local
index with the full registry list.

Recovery distinguishes a context mismatch from a topology mismatch and from a
valid phase with a wrong index. Older checkpoints without topology fields are
accepted only when the workflow can unambiguously resolve the graph from the
saved context; their first successful checkpoint writes the metadata while
preserving the same run, conversation, and artifact identities. If a dynamic
graph cannot be reconstructed safely, the checkpoint remains inspectable and
is reported as `checkpoint_topology_metadata_missing`; it is never reset to
`INIT` implicitly.

The built-in `reconstruct_site` runner resolves its `static`, `application`,
`production`, and `custom` active plans from the persisted plan version,
profile, and selected phase names. Thus, for example, `final_validation` in a
static run has the active-plan index `19`, not the full registry index `40`.

The framework codecs cover `WorkflowContext`, `CodePlanContext`, and
`CreateWorkflowContext`. A plugin with a custom runner/context must opt in
explicitly; `create_workflow` rejects a generated custom runner that omits
either hook:

```python
class MyWorkflow(WorkflowPlugin):
    @classmethod
    def checkpoint_context_to_payload(cls, context):
        return {"state": context.state.name, "result": context.result}

    @classmethod
    def checkpoint_context_from_payload(cls, payload, memory=None):
        return MyContext(
            state=MyState[payload["state"]],
            result=payload["result"],
            shared_memory=memory,
        )
```

The payload must be bounded JSON-compatible data and must attach the supplied
session memory rather than creating another conversation. If the hook is not
implemented on a custom runner, deterministic authoring validation fails. A
legacy or manually installed plugin may still be runnable, but an Esc pause
fails closed and requires `/workflow reset`; it is never silently restarted
from its first phase.

Per-phase models come from `[workflows.create_workflow]`:

```toml
[workflows.create_workflow]
design_model   = ""             # empty → execution.model
generate_model = "claude-opus-5"
validate_model = ""
summary_model  = ""
```

### What the generated workflow should look like

The authoring prompt steers the agent toward the right configuration boundary:

- rely on the inherited `WorkflowPlugin.build_runner()` when declarative
  `PhaseSpec` values are enough;
- define a custom stateful runner when the workflow needs conditional branches,
  loops, retries, transformed context, parallel work, phase-specific tools, or
  custom completion gates;
- define typed `WorkflowParams`, `get_phase_models()`, and `build_params()` for
  values supplied by `[workflows.<name>]` in TOML; and
- include a copy-ready `agenthicc.toml` template when the workflow needs
  configurable model or phase settings.

### Custom stateful runners generated by `create_workflow`

For non-trivial specialized behavior, the authoring agent is encouraged to
generate a runner shaped like `code_plan` and `create_workflow` themselves,
rather than hiding control flow in one generic phase prompt. The generated source
should contain:

1. a typed `State(Enum)` with all non-terminal and terminal states;
2. a typed `@dataclass` context carrying the user intent, run id, current state,
   phase iteration, shared memory, phase outputs, failures, and workflow-specific
   data;
3. one bounded asynchronous function for each non-terminal state;
4. a `run(intent)` driver that initializes the context and advances it with
   `while not state.is_terminal` and `match state` dispatch; and
5. a `resume(context)` implementation that uses the same state functions and
   transitions, never `return await self.run(context.intent)`; and
6. `checkpoint_context_to_payload()` and
   `checkpoint_context_from_payload(payload, memory=None)` methods on the
   plugin. They must serialize the state and resumable artefacts, exclude live
   resources such as session memory/events/locks, and reattach the supplied
   session memory during restore. Every phase prompt must also tell the agent
   to ask focused questions through `ask_user` when requirements are missing or
   materially ambiguous instead of guessing.

Every ordinary exception must reach the framework failure finalizer. A valid
typed context is resumable regardless of whether the exception came from the
provider, a tool, validation, a timeout, cancellation, or an unknown extension.
Do not pass `recoverable=False`, turn an exception into rejected phase output,
mark the run complete, or start a fresh `INIT` run. Only missing typed state or
a failed durable checkpoint may produce a diagnostic-only disposition.

Each state function should return the next state explicitly after handling its
success, retry, rejection, and failure paths. It should update phase events and
carry structured handoff data just as `CodePlanRunner` and
`CreateWorkflowRunner` do. Use `BaseWorkflowRunner` for an independent state
machine. Use `CodePlanRunner` and its public `run_phase()` only when the
generated workflow intentionally composes with CodePlan; changing
`CodePlan.phases` alone does not change the CodePlan runner. A custom runner is
not needed for a genuinely simple declarative `PhaseSpec` graph.

The workflow never writes API keys and never silently edits a TOML file. Copy any
generated template into the project's `.agenthicc/agenthicc.toml` (or another
explicitly selected config file), restart the session to load configuration, then
run `/workflows reload` after changing the Python workflow. Provider selection
remains session-wide; a generated workflow must not claim to support per-phase
provider switching.

Use `/workflow call create_tools <intent>` to author tools and
`/create-commands <instructions>` to author slash commands. The session
reloads newly published tools before delivering the workflow return.
[Tool authoring](tools.md#author-tools-with-create_tools)

## Inspect tools and workflows

Use the registry overlays to inspect what the current session can execute:

```text
/tools
/workflows
```

Both commands are immediate read-only commands and show selectable entries
with descriptions and details. `/tools` includes built-in, project, and
discovered MCP tools, and labels each tool `builtin` or `plugin`; `/workflows`
includes source, phase topology, runner type, and mode bindings. Press Enter
for details and Esc to close, just as with `/commands` and `/skills`.

Use `/workflows reload` after adding or editing a workflow file or package. It rebuilds the
session registry in place and reports added or removed workflow names; if
discovery fails, the previous registry remains active. In the workflows
overlay, press Enter on a workflow and then Enter again on its details page to
place `/workflow <name>` in the input panel without submitting it.

To resume from a visual list instead of copying a run ID, use:

```text
/workflows runs
```

The selector refreshes the durable checkpoint index when it opens and shows
recoverable runs in descending checkpoint time order. It includes both
explicitly paused runs and runs found in `running`/`resuming` state after an
interruption. The table is paginated; use the arrow keys for adjacent rows,
PageUp/PageDown for page jumps, and Home/End for the bounds. Enter resumes the
selected run immediately. This invokes the same rehydration, compatibility
validation, conversation/journal restoration, and atomic live-owner claim as
`/workflow resume <run-id>`; the overlay never claims or starts a run itself.
If another live agenthicc process owns the run, the normal
`run_already_claimed` diagnostic is shown and no duplicate execution starts.

## How user workflows are discovered

Workflow discovery happens when a TUI or headless session starts. The registry
loads sources in this order:

1. Built-in workflows
2. User-global Python files in `~/.agenthicc/workflows/`
3. Project-local Python files in `.agenthicc/workflows/`

Later sources replace an earlier workflow with the same `name`, so a project
workflow can intentionally override a user-global or built-in workflow. Files
and workflow directories whose names start with `_` are skipped. Legacy single
Python files may define more than one named `WorkflowPlugin` subclass. A
directory workflow is discovered when it contains `runner.py`; its sibling
Python modules are loaded as the same temporary package, so relative imports
for workflow-specific tools work during startup and `/workflows reload`.

Workflow files are Python code, so a project workflow is imported only after
`agenthicc trust add` records trust for its exact content — every Python file
in a workflow package counts, because the package imports them. An untrusted or
edited workflow is skipped with a warning. Tool capabilities, modes, and
approvals still apply when phases run.

The registry is built once per session by default. Editing a workflow file can
be picked up with `/workflows reload`; a session restart remains appropriate
when changing dependencies or other process-level state.

## CLI and headless execution

Workflows can run without the interactive workspace, which makes them usable in
automation and CI:

```bash
uv run agenthicc workflows list --json
uv run agenthicc workflows run code_plan --intent "Implement the requested change"
printf '%s\n' "Run the verification workflow" \
  | uv run agenthicc --headless --workflow code_plan
```

`workflows run` emits a single result. `--headless --workflow NAME` emits a
ready record followed by one JSON result per non-empty stdin line, reusing one
durable session. Add `--mode MODE` to choose the runtime policy supplied to
the workflow runner. For the interactive TUI, the same flags select the
initial mode and workflow; an explicit workflow overrides the mode default.
Both paths construct the selected plugin through
`WorkflowPlugin.build_runner`, so specialized built-ins and project workflows
use the same runner contract as the TUI.

Headless approvals fail closed. Approval-gated actions are denied unless the
invocation explicitly supplies `--dangerously-skip-permissions`; this flag
should only be used in a trusted automation environment. It does not bypass
the workspace boundary: headless outside-workspace requests require an
explicit scope-aware approval adapter. Recorded workflow approvals retain the
canonical workspace target and operation, so replay cannot authorize a
different parent path by position alone.

## Minimal plugin

Place a legacy Python file, or a package directory containing `runner.py`, in
`.agenthicc/workflows/` or `~/.agenthicc/workflows/`:

```python
from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin


class ResearchWorkflow(WorkflowPlugin):
    name = "research"
    description = "Inspect a project and report findings."
    mode_bindings = ["Yolo", "Plan"]
    phases = [
        PhaseSpec(
            name="research",
            agent_type="explorer",
            max_turns=20,
        ),
    ]
```

The loader scans both project-local and user-global directories. Project
definitions take precedence over user definitions with the same name. Files
starting with `_` are skipped.

The file/directory name does not have to match the class name, and the class
does not need a separate registration call. Give the plugin a non-empty `name`, then
verify discovery with `uv run agenthicc workflows list --json`.

## PhaseSpec essentials

| Field | Purpose |
|---|---|
| `name` | Stable phase identifier |
| `agent_type` | Agent registry role such as `planner`, `executor`, `reviewer`, or `auto` |
| `max_turns` | Agent-loop bound for the phase |
| `next` | Normal next phase |
| `on_reject` | Phase to run when the output is rejected |
| `on_error` | Reserved error-transition metadata; not currently executed by the generic runner |
| `max_iterations` | Bound for a rejection/retry loop; `-1` has sentinel semantics in current code |
| `mode_override` | Runtime mode used while the phase runs |
| `allowed_capabilities` | Phase ceiling for tool capabilities |
| `allowed_capabilities_override` | Explicit capability ceiling taking precedence over the role default |
| `parallel_with` | Other phases that may be launched together |
| `output_schema` | Structured output extraction label |
| `system_prompt_override` | Generic-runner phase prompt seed; replaces the selected role prompt, while the base system prompt and framework policies remain in force |
| `require_explicit_completion` | Continue until `mark_execute_complete()` is called |
| `require_plan_finalization` | Continue until `finalize_plan()` is called |
| `require_explicit_review` | Continue until `approve_review()` or `reject_review()` is called |

### Phase prompt precedence and cache placement

`system_prompt_override` is singular and is a field on `PhaseSpec`. It applies
automatically only when the plugin uses the inherited declarative
`WorkflowRunner`. The generic runner resolves the phase prompt in this order:

```text
non-empty PhaseSpec.system_prompt_override
    ↓ otherwise
AgentsRegistry.get_role_system_prompt(PhaseSpec.agent_type)
    ↓ then, for both branches
requirements-clarification policy
phase-transition-tool instructions
```

The override replaces only the role-specific prompt. It does not replace the
global base contract (`BASE_SYSTEM_PROMPT`), remove security/capability enforcement, or remove
the framework instructions that tell the agent to ask questions and use
transition tools. The current phase task, original intent, phase artifacts,
and retry context are separate dynamic context supplied by the runner. A
`human` phase does not invoke an agent turn, so there is no agent system prompt
for `system_prompt_override` to affect.

The cache-aware prompt contract makes an important distinction between the
logical phase prompt and the provider request fields. For a contract-native
workflow turn, the provider-facing request is organized as follows:

| Request region | Contains | Cache behavior |
|---|---|---|
| Stable system prefix | Base system prompt, workflow identity, immutable workflow/cache policy | Stable across phase turns when the workflow/provider contract is unchanged |
| Dynamic context | `system_prompt_override` or role prompt, question policy, transition instructions, tool descriptions, artifacts, summaries, and current task | Appended/rebuilt as phase context; not part of the stable cache prefix |
| Tool list | Capability-filtered tools, ordered with stable tools before phase-local tools | Schemas and ordering are controlled by the prompt contract; authorization remains independent of caching |

This means phase-specific instructions can change from `plan` to `execute`
without deliberately invalidating the stable system prefix. Do not put phase
state, rolling summaries, user answers, or per-phase artifacts into
`stable_system_prompt`/the stable contract. The custom-runner cache contract
is described in [Cache-stable workflow turns](#cache-stable-workflow-turns) above.

### Custom runner boundary

Plugins that override `build_runner()` and implement phase functions—such as
`code_plan`, `create_workflow`, and the specialized book/site workflows—own
their phase prompts. Their phase methods call the explicit turn API:

```python
await self.run_phase(
    intent=context.intent,
    text=current_phase_context,
    system_prompt="You are in the VERIFY phase. Check the artifact and report blockers.",
    stable_system_prompt=CACHE_CONTRACT,
    shared_memory=context.shared_memory,
    tools=phase_transition_tools,
)
```

In this path, `system_prompt=` is authoritative and
`PhaseSpec.system_prompt_override` is not read automatically. A custom runner
may deliberately reuse the metadata, but it must fetch the phase spec and pass
`spec.system_prompt_override` to `run_phase()` itself. The explicit prompt is
still augmented by the shared requirements/question and transition policy at
the turn boundary, and it remains dynamic for cache purposes.

Inspect `workflows/plugin.py` before relying on a field. The code-plan runner
has specialized state-machine behaviour and not every declarative field is
necessarily its execution source of truth today.

## Parameters and model overrides

`WorkflowParams` and `[workflows.<name>]` configuration allow tunable workflow
values. The end-user setup, custom `build_params()` example, and configuration
precedence are documented in [Custom workflows and TOML configuration](custom-workflows-and-config.md).
For example, the built-in `code_plan` workflow accepts:

```toml
[workflows.code_plan]
plan_model = ""
execute_model = "claude-haiku-4-5"
review_model = ""
summary_model = ""
```

Custom plugins receive the raw section through `build_params()`. A generic
plugin gets the base `WorkflowParams`, which has no custom settings, unless it
overrides `build_params()` with its own typed `WorkflowParams` subclass.

The model override is phase-specific, but provider selection is not: the
current session uses one `[execution].provider` and phase parameters replace
only the model. Do not add a per-phase `provider` key expecting the default
runner to switch transports.

## Composite workflows

To extend `code_plan`, subclass `CodePlanRunner`, call `super().run(intent)`,
and use the public `run_phase()` method for the additional work. The plugin
must override `build_runner()` so the registry selects the custom runner:

```python
from agenthicc.workflows.code_plan import CodePlanRunner
from agenthicc.workflows.code_plan.definition import CodePlan


class DocumentationRunner(CodePlanRunner):
    workflow_name = "code_plan_docs"
    total_phases = 5

    async def run(self, intent: str):
        ctx = await super().run(intent)
        if ctx.plan or ctx.execute_summary:
            await self.run_phase(
                intent=intent,
                text=(
                    f"[PLAN]\n{ctx.plan}\n\n"
                    f"[IMPLEMENTATION]\n{ctx.execute_summary}\n\n"
                    "Review and update the project documentation."
                ),
                system_prompt="You are the documentation update phase.",
                mode="Yolo",
                max_turns=12,
                shared_memory=ctx.shared_memory,
            )
        return ctx


class CodePlanDocs(CodePlan):
    name = "code_plan_docs"
    description = "Plan, implement, review, summarize, then update docs."
    mode_bindings = ["Plan"]

    @classmethod
    def build_runner(cls, config, mode_manager):
        return DocumentationRunner(config, mode_manager)
```

This is the same extension pattern used by the working
`.agenthicc/workflows/code_plan_docs.py` example in the sibling
`python-password-generator` project. `runner_factory()` is historical API
terminology; current dispatch calls `build_runner(config, mode_manager)`.

## Tools and context

The runner can supply project tools, MCP tools, memory tools, skills, mention
content, approval/question tools, and semantic search. A phase must receive the
same context dependencies whether it is generic or code-plan based. Missing
memory or question tools in a runner is a correctness bug, not a documentation
choice.

When the optional CloakBrowser or Playwright integration is selected, the same
session-scoped browser tools are also supplied to direct turns and custom
workflow phases. A browser-capable phase should declare `NETWORK` plus `READ`
for observation or `NETWORK` plus `WRITE` for interaction. Generated workflows
may import Playwright directly; that code runs as ordinary Python and bypasses
the session browser tools' capability, domain, and checkpoint policies. Prefer
injected `playwright_*` tools when those policies are required. Direct
CloakBrowser package imports remain rejected. `create_workflow` keeps design and
validation phases browser-free unless a downstream author intentionally changes
that policy.

### `site_imitate` is mobile-first

`site_imitate` always treats responsive mobile behavior as a required workflow
invariant. Its stable phase contract requires mobile-first layouts that work at
approximately 320px, 375px, 768px, and desktop widths without horizontal
overflow, with responsive navigation, readable typography, responsive images,
and usable touch targets. Every component verification must include responsive
evidence, and the final verification tool rejects a success summary that does
not mention mobile, responsive, or viewport checks.

### Website reconstruction workflows: choosing the right one

`copy_website`, `site_imitate`, and `reconstruct_site` are related but serve
different levels of fidelity and project scope. The spelling of the registered
workflow is `reconstruct_site` (not `reconstuct_site`). All three are built-in,
manually selected workflows and are available through the normal workflow
registry:

```text
/workflow site_imitate
/workflow copy_website
/workflow reconstruct_site
```

The next user message supplies the reference URL and/or the desired product
intent, depending on the workflow's phase prompts.

| Workflow | Primary purpose | Reference analysis | Build and validation scope | Choose it when |
|---|---|---|---|---|
| `site_imitate` | Adapt the visual language of a reference site to a new use case | A focused `analyze` phase produces an analysis and component plan; the contract is not organized around a dedicated Playwright study/report phase | `plan → scaffold → build/verify` per planned component → `final_verify`; mobile-first responsive behavior is a hard invariant | The reference is inspiration or a design direction and the new product, content, and component structure matter more than pixel-level copying |
| `copy_website` | Rebuild a known website with high visual and structural parity | Explicit `extract_target` and Playwright-driven `site_study` phases collect target pages, desktop/mobile observations, and screenshots, then create a design specification | `design_spec → scaffold → implement_layout → implement_pages → implement_data → responsive_pass → parity_verify → final_report`; parity rejection can send work back to layout implementation | The target is a live site that should be reproduced closely, including its layout taste, page structure, responsive behavior, and visual details |
| `reconstruct_site` | Produce a broad, production-oriented reconstruction of a reference site | Deep discovery covers routes, assets, content, interactions, architecture, and design-system evidence | A large staged graph covers bootstrap, shell/components, per-route pages, data, responsive/visual/interaction validation, accessibility, performance, fidelity, infrastructure, package commands, scripts, documentation, and final validation | The result must be a substantial application with an audited implementation and operational/deployment artifacts, not only a visual clone |

#### `site_imitate`: lightweight design adaptation

This is the smallest of the three workflows. It first analyzes the reference
and plans the components needed for the new purpose. It then scaffolds the
application and repeatedly enters a component-level `build`/`verify` cycle,
followed by a site-wide final verification. Its dynamic phase count therefore
depends on how many components the planning phase identifies.

The workflow deliberately emphasizes the new use case and a responsive,
mobile-first result. Its verification contract checks mobile, tablet, and
desktop behavior, overflow, navigation, and touch interaction. It does not
promise that every route, asset, interaction, deployment target, or pixel-level
detail from the reference will be inventoried and reproduced.

#### `copy_website`: focused, Playwright-assisted parity

This workflow is a fixed ten-stage pipeline. It extracts and normalizes the
target first, studies the site with Playwright across viewports, turns that
evidence into design tokens/component and data maps, and then implements the
application. The later responsive pass and `parity_verify` phase are explicit
parts of the contract rather than optional follow-up work. The verifier records
discrepancies and can reject back to `implement_layout` for another fix cycle.

`copy_website` is consequently more demanding than `site_imitate` about
observing a specific live target, but narrower than `reconstruct_site` about
production infrastructure and repository operations. It is the appropriate
middle ground for “copy this site closely and make the result mobile-friendly.”

#### `reconstruct_site`: comprehensive reconstruction and hardening

This workflow has the broadest phase graph. Its early stages build inventories
of routes, assets, content, visual evidence, and interactions before the
architecture and design system are fixed. Implementation then proceeds through
the global shell, shared components, dynamic route/page work, and the data
layer. Quality stages separately exercise responsive behavior, visual parity,
interactions, accessibility, performance, and a final fidelity pass.

It also includes project-operability stages that the other two workflows do
not require as part of their normal contract: SQLite, Prisma, TanStack Query,
environment configuration, Docker, Netlify, Caddy, package commands, scripts,
and documentation, each with corresponding verification phases. Its runner
supports controlled re-entry to an earlier phase when a later validation result
exposes a defect. Use it when “reconstruct” means to investigate and deliver a
complete application surface, not merely to imitate the appearance of a page.

#### `reconstruct_site`: evidence, profiles, and cache behavior

`reconstruct_site` uses the authoritative plan in
`agenthicc.workflows.reconstruct_site.evidence_plan`. The plan contains the
41 canonical phase names, handlers, retry limits, model keys, capability
declarations, artifact kinds, and profile membership. The runner validates the
registry `PhaseSpec` names against that plan at import time and uses the same
plan for fresh execution, resume, progress, model lookup, and re-entry. The
overall counter is therefore the selected graph size (20 for `static`, 21 for
`application`, and 41 for `production`); the repeated route phase is rendered
separately as `page completed/total`.

Select a profile explicitly in the workflow parameters when scope matters:

```toml
[workflows.reconstruct_site]
profile = "static"       # static | application | production | custom
max_reentries = 3

[workflows.reconstruct_site.phase_models]
recon = "fast-research-model"
visual_validation = "vision-model"

# Optional deterministic browser matrix. Omit it for the mobile/tablet/
# desktop defaults (390x844, 768x1024, 1440x900).
[[workflows.reconstruct_site.viewports]]
viewport_id = "mobile"
width = 390
height = 844
touch = true
```

`custom_phases` is accepted as a comma-separated value or a list by the
configuration loader. It must follow the canonical order and include `init`,
`research_gate`, and `final_validation`; omitted phases are recorded in the
manifest with a reason. Profile selection is retained on resume and cannot
silently change the graph for an existing run. `research_gate` is a hard,
tool-controlled boundary: bootstrap cannot begin until the route/viewport/
visual-state/interaction/responsive coverage matrix has a complete baseline,
or the user has explicitly accepted named unavailable cells.

The opening research sequence is evidence-first: `recon` discovers every
in-scope surface, `visual_research` records reference screenshots and measured
rendering observations, `interaction_analysis` records action/state traces,
`content_assets` inventories content/fonts/icons/media, and
`responsive_research` compares the same surfaces across the mobile, tablet,
and desktop matrix. `architecture` and `design_system` may write planning
artifacts but do not mutate the application. The typed contracts live in
`agenthicc.workflows.reconstruct_site.research`; implementation and later
validation consume the resulting `fidelity_baseline` by artifact reference.

The research handoff is deliberately split between detailed files and a small
transition payload. Each research phase prompt tells the agent to use the
ordinary workspace `write_file` tool and save its complete findings as
Markdown under the run's target directory before calling its transition tool:

| Phase | Required Markdown handoff | Transition call |
| --- | --- | --- |
| `init` | `<output_dir>/research/initial_state/initial-state.md` | `submit_initial_state(...)` |
| `recon` | `<output_dir>/research/reconnaissance/route-inventory.md` | `submit_route_inventory(summary)` |
| `visual_research` | `<output_dir>/research/visual/visual-observations.md` | `submit_visual_spec(summary)` |
| `interaction_analysis` | `<output_dir>/research/interaction/interaction-analysis.md` | `submit_interaction_inventory(summary)` |
| `content_assets` | `<output_dir>/research/content_assets/asset-inventory.md` | `submit_asset_inventory(summary)` |
| `responsive_research` | `<output_dir>/research/responsive/responsive-observations.md` | `submit_responsive_research(summary)` |
| `architecture` | `<output_dir>/research/architecture/architecture.md` | `submit_architecture(summary)` |
| `design_system` | `<output_dir>/research/design_system/design-system.md` | `submit_design_system(summary)` |

For `recon` through `design_system`, `summary` is the only required
transition-tool parameter. It is a short handoff describing what the agent
submitted; it is not a replacement for the detailed Markdown. The transition
tools only record that summary and release the phase boundary. They do not
create, read, validate, or require the Markdown files, so an agent can write
multiple documents when one file is not enough. The runner may retain compact
internal evidence and checkpoint the summaries, but it never treats that
internal record as the agent's research body. `init` is the intentional setup
exception because it must collect the reference URL and output directory that
the later prompts use.

The same handoff rule applies to the later implementation phases that expose a
`submit_*` transition: the phase prompt tells the agent to write the work and
evidence into the relevant project files or documentation before submitting its
short summary. The transition records the summary and changes state; it is not
a file-creation mechanism.

Every run writes a durable evidence package below the authorized workspace:

```text
.agenthicc/reconstruct_site/<run-id>/
  manifest.json
  phases/<phase>/<attempt>/<kind>-<sha256-prefix>.<suffix>
```

Research observations, phase receipts, validation summaries, and browser
evidence are content-addressed and published with atomic manifest revisions.
The checkpoint stores the manifest path, revision, artifact IDs, hashes,
screenshot IDs, stale IDs, profile, and a bounded digest—not the large research
bodies. On resume, hashes are checked before reusing an artifact. A missing,
unreadable, changed, or malformed artifact produces a recoverable integrity
diagnostic; it is never treated as completed work. No artificial one-megabyte
checkpoint limit is applied: JSON and filesystem/provider limits remain real
operational errors.

Screenshots are linked to the existing Playwright or CloakBrowser artifact
store, not copied through an unapproved browser client. Each record contains
route, sanitized URL, viewport, dimensions, device scale, page state, role,
backend, artifact ID, content hash, and `complete`/`degraded` status. Repeating
the same capture is idempotent. If a browser is unavailable, the manifest says
which capability is unavailable and records degraded evidence without
inventing an image.

All phase turns, retries, page iterations, validation re-entry, and resume use
the parent session conversation and memory. Stable workflow policy and the
compiled capability-filtered tool bundle remain unchanged within a cache epoch;
phase prompts, answers, routes, artifacts, and validation results are dynamic
context. The next phase starts a new epoch after a tool reload. A backend or
configuration change can call `runner.invalidate_phase_tools(reason=...)` to
start an epoch explicitly. Cache metadata records eligibility and fingerprints.

Visual and interaction rejection tools accept an explicit phase target. An
unknown or incompatible target returns a structured error and leaves the phase
active. A valid target stales the target phase's and downstream artifact kinds,
records the source/target/reason, and consumes the bounded re-entry budget.
This preserves unaffected route/asset research while forcing dependent work to
be revalidated.

The research-fidelity contract is implemented in
[PRD-178](https://github.com/agenthicc/agenthicc/blob/main/prds/prd-178-reconstruct-site-ui-fidelity-research.md). It
requires the opening research phases to account for every in-scope
route/surface, viewport, visual state, interaction trace, responsive rule, and
asset before implementation begins, with a tool-controlled completeness gate.
The runtime includes both `responsive_research` and `research_gate`. A run
cannot enter `bootstrap` until the gate tool approves a complete baseline or
the user explicitly accepts named unavailable cells.

#### Shared runtime guarantees and important boundaries

The workflows differ in purpose, not in the workflow-engine guarantees. They
are registered built-ins, use typed workflow context, persist phase artifacts
through the checkpoint hooks, and advance only through their transition tools.
Agent prose alone cannot silently move a run to the next phase. They are all
manual-only entries (`mode_bindings = []`), so select one explicitly rather
than expecting an ordinary turn to start it.

Their shared guarantees do not make their contexts interchangeable. A resumed
`copy_website` run restores its study/design/parity artifacts; a resumed
`site_imitate` run restores its component plan and per-component verification;
and a resumed `reconstruct_site` run restores its route, architecture,
implementation, validation, and infrastructure state. Browser/page handles
are live process resources and are not serialized into a checkpoint; a resumed
browser phase must reopen an approved target and recreate its live handles.

The optional browser integration is also not the selection criterion by itself:
`copy_website` explicitly makes Playwright-based study part of its phase
contract, while `site_imitate` and `reconstruct_site` are defined by their
analysis/reconstruction scope and may receive browser tools from the session
when configured. Choose based on the required outcome and evidence, not only
on whether browser tools happen to be available.

## Resume and failure behaviour

Workflow state is represented by `WorkflowRun`, phase outputs, kernel events,
and durable conversation state. A resumable implementation must preserve:

- the current phase and run id;
- completed phase history and outputs;
- plan, execution, and review summaries;
- rejection/retry counters and approval state;
- idempotent tool results for interrupted turns.

Parallel failures must not be logged and ignored as if the phase succeeded.
They should produce explicit workflow state and a test for the chosen policy.

Current implementation caveats to account for when authoring workflows:

- Phase graph references are not validated at discovery time; invalid `next`
  or `on_reject` names are found only during execution. Workflows authored
  through `create_workflow` are the exception: its validate phase resolves every
  edge before the run can finish.
- `on_error` is declared on `PhaseSpec` but is currently reserved rather than
  an active transition hook.
- Generic parallel-phase failures are logged while the workflow may continue;
  do not rely on parallel execution for an all-or-nothing result without
  testing that policy.
- `CodePlanRunner` owns its own state machine and prompts. Changing
  `CodePlan.phases` does not redefine the built-in `code_plan` execution path;
  use a custom runner for changes to that flow.
- Generic workflows do not automatically receive every specialized
  `code_plan` question/completion tool. Test the tools exposed to each custom
  phase explicitly.

## Troubleshooting

- Workflow missing: check syntax/import warnings and the exact plural
  `.agenthicc/workflows/` directory.
- Unknown agent type: inspect the agent registry and its project/user
  precedence.
- No write tools: check active mode, agent role capabilities, and approvals.
- Resume loses context: inspect the journal and `WorkflowRun` phase outputs,
  not only the visible transcript.
- Browser resume loses a live page: this is intentional. Inspect checkpoint
  browser metadata and reopen an approved URL explicitly; live page objects
  are never deserialized into a process. Browser handles are opaque and scoped
  to the session, and reusing a mutating call's `operation_id` returns its
  cached receipt without repeating the action.
- `/workflow` does nothing: ensure it is in the canonical built-in command
  registry and intercepted before generic slash dispatch.
- `create_workflow` is unknown: restart the session after upgrading and verify
  that the built-in workflow registry contains it. The command selects the
  authoring workflow; the following ordinary input is the intent.
- Custom runner is ignored: implement `build_runner()`, not the historical
  `runner_factory()` hook, and restart the session after changing the file.

The known workflow correctness findings are retained in
`docs/reference/workflow-review.md` and prioritized in PRD-138 P1.1.
