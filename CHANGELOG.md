# Changelog

All notable changes to `agenthicc` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Changed (breaking) — a failed provider call says why, how long it keeps trying, and stops (UXR-06)

- The live retry line names the failure's own cause (`Server error from anthropic (HTTP 500)`,
  `Cannot connect to 127.0.0.1:9 (connection refused)`), the attempt out of its limit, and when
  the retries stop (`gives up in 8m`, or `no time limit`). The host is shown without user
  information, path or query. A rejected key names the variable it was read from and the profile.
- A retry episode that fails the turn no longer prints its own summary row: the failure block is
  the one notice and carries the counts. Episodes that recovered keep their row.
- **Defaults changed.** `[execution] transport_retry_max_total_s` is now `600` (was `0`: retry
  without a time limit), and `irrecoverable_error_max_retries` is now `1` (was `5`). Set
  `transport_retry_max_total_s = 0` to keep retrying for as long as the attempts last.
- A 429's `Retry-After` header now sets the wait when it is longer than the back-off.
- Retry events record `cause`, `host` and `network` in optional fields; older logs replay unchanged.

### Reverted — `create_workflow` (owner decision, 2026-11-30)

- The `src/agenthicc/workflows/create_workflow/` directory is reset to its state at commit
  `ab27d2d0` (2026-11-22). That removes PRD-271 (one module per phase, `layout.py`, `template.py`),
  PRD-272 (editable phase plans: `plan.py`, `add_phase`, `set_transition` and the other plan tools),
  PRD-273 (`prompts.py`, `toolsets.py` and the per-phase tool surface) and PRD-276 (single-mode
  advisory validation). The design phase records a design with `finalize_design(workflow_name,
  design)` again, and validation is the earlier blocking validation.
- What changed outside the directory so the tree stays coherent: the plan fields are gone from the
  `create_workflow` checkpoint (a checkpoint that still carries a `phase_plan` key loads; the key is
  ignored); the tests and the shared test helper of the removed features are deleted and the
  earlier versions of the others restored; the documentation of the removed modules is removed.
- `src/agenthicc/workflows/phase_plan.py` (the run-time work-plan helper added with PRD-272) is
  left in place and is now used only by its own tests.
- One difference from the exact earlier tree: `smoke.py` reads a context's `run_id` through one
  helper instead of repeating `getattr`, which keeps the type-audit baseline unchanged.

### Added — subagents: continue, depend, route, and see the cost (SUBAGENT-27, 28, 29, 30, 26)

- **Continue a finished worker with its history** (SUBAGENT-27). A worker that has finished can be
  continued with the conversation it already had, under the same policy ceiling (a child's policy
  only narrows), counted against the turn limits, and visible in the transcript.
- **Per-task model and effort** (SUBAGENT-28). A task in `spawn_subagents` can carry its own
  `model` and `effort`, validated in one place. A per-task timeout, turn limit or budget is not
  added.
- **Task dependencies inside one pool** (SUBAGENT-29). A task can depend on others in the same
  call. A cycle or an unknown id is refused with a named reason, and a dependent task waits on
  its dependencies with no deadline.
- **A worker on another provider profile** (SUBAGENT-30). A task can name a saved provider
  profile. The choice goes through the Safe, Plan and Yolo ceiling and never copies credentials
  into a worker prompt.
- **A pool's and a worker's token and cost total** (SUBAGENT-26) show in the subagent panel. A
  cost that cannot be known is shown as unknown, not as zero.

### Changed — subagent defaults and isolation (SUBAGENT-22, 23, 24, 25)

- **A worker's default context is the model's usable window** (SUBAGENT-22), about 159,000 tokens
  for a 200,000-token window, not 8,000. A role's `context` and `subagents.default_context`
  still win. Long workers send more input per call, and a pool that relied on the default runs
  once more after the upgrade because its resume fingerprint changes.
- **A worker is told its nesting depth** (SUBAGENT-23): its depth, the levels it has left, and
  whether `spawn_subagents` is available. The depth-limit refusal says
  `Remaining nesting levels: 0`.
- **A retried file-changing worker gets a fresh worktree** (SUBAGENT-24), cut from a fresh
  snapshot of the parent's state, and its patch is applied back with `git apply`. A retry that
  needs a worktree and cannot get one is refused with `SubagentAdmissionError`, and no worker
  runs.
- **Git-ignored files and trusted setup in pool worktrees** (SUBAGENT-25). A `.worktreeinclude`
  file (git glob pathspecs, only git-ignored files, no symlinks, size and count limits) copies
  small files such as `.env` into each worktree. The `[[setup]]` steps of a trusted
  `.agenthicc/environment.toml` run in every pool worktree inside the Bubblewrap sandbox, and
  fail closed. Setup output becomes the worktree's base, so it is never harvested as the
  worker's change.

### Removed — every subagent time cap (SUBAGENT-31, breaking)

- **Subagents have no time limit of any kind**: no per-call `timeout_s`, no per-role
  `max_turn_time_s`, and no stuck-worker diagnostics tied to a limit. A worker runs until it
  finishes, fails or is stopped on purpose. Removed: `spawn_subagents(timeout_s=...)`, the
  `timeout_s` of `SubagentPool`, `SubagentWorker` and `run_pool`,
  `SubagentTypeSpec.max_turn_time_s`, `DEFAULT_SUBAGENT_TIMEOUT_S`, `WorkerState.timeout_s` and
  `timeout_ratio`, `SubagentPoolState.stuck_workers`, and the matching event fields. Pool events
  already stored with `timeout_s` still replay. The question timeout of `ask_parent` and
  `ask_peer`, the `collect_subagent_results(wait=true)` cap, the provider request timeout and the
  parent turn watchdog are unchanged. This also undoes SUBAGENT-21 (a role's own timeout as the
  default), which was on `main` only briefly.

### Added — editable phase plans (PRD-272)

- **The design is a phase plan.** The design phase builds it with `add_phase`, `update_phase`,
  `remove_phase`, `set_transition`, `remove_transition` and `show_phase_plan`, and ends with
  `finalize_design(summary, workflow_name)` (it was `finalize_design(design, workflow_name)`).
  Every edit commits a receipt; the plan is on the run's context, so it is checkpointed and an
  interrupted design resumes with the agreed phases. `finalize_design` is refused, naming each
  defect, while the plan has an unknown transition target, no start phase, an unreachable phase or
  no ending phase.
- **The plan names the files and is checked against the code.** The finished design lists
  `phases/<name>.py` for each phase. Validation compares the plugin's phases, order,
  `next`/`on_reject`/`on_error` edges, `agent_type`, `mode_override` and `max_turns` with the plan,
  and checks that a phase designed with a gate defines `gate(runner, ctx)`, and reports each difference as a warning naming
  the phase (`plan` category). `validate_workflow_cache_contract()` runs the same comparison. A
  checkpoint written after the design phase without a plan is refused on restore.
- **An opt-in editable work plan for generated workflows.** `agenthicc.workflows.phase_plan`
  offers `WorkPlan` and `make_work_plan_tools` (`append_unit`, `insert_unit`, `postpone_unit`,
  `bring_forward_unit`, `skip_unit`, `delete_unit`) with stable ids, receipts, logical deletion and
  bounded sizes. `create_workflow` teaches it through the new `describe_work_plan_helper()` tool.
  No tool lets a running workflow define a prompt, a tool or a capability. `goal_flow` is unchanged.
- Not included: opening a published workflow's plan to change one phase.

### Changed — create_workflow validation has one mode, and it advises (PRD-276)

- **No strictness switch.** `validate_workflow_file` lost its `strict_cache_contract` parameter.
  Every check always runs: checkpoint topology, error recovery, phase lifecycle, transition tools,
  prompt cache, capabilities, optional integrations, question policy, phase metadata and the
  PRD-271 layout checks.
- **Findings are warnings.** The report's `result` is `PASS`, `WARNING` or `FAIL`, and a warning no
  longer blocks `approve_workflow`. The validating agent reads the warnings and decides.
- **Only an unloadable package fails**, and `errors` holds only those findings: no `runner.py`, a
  syntax error, a symlink or a path outside the project, an import that raises, no plugin of the
  approved name, a runner the smoke run cannot construct, or a custom runner whose checkpoint
  codec does not round-trip its context.
- **Accepted warnings are recorded.** The publication receipt carries `accepted_warnings`, and the
  summary phase lists each one for the user.

### Changed — create_workflow authors one module per phase (PRD-271)

- **The instructions ask for a package, not one large `runner.py`.** The design and generation
  prompts state the layout: `runner.py` stays the entry point and holds the plugin class, the
  `PhaseSpec`s and the runner class with `run()`, `resume()` and the dispatch loop; `state.py`
  holds the state enum, the context and the checkpoint codec; `contract.py` holds
  `CACHE_CONTRACT`; and each phase is a module `phases/<phase>.py` exporting `PROMPT`,
  `make_tools(event, data)`, `run(runner, ctx, memory)` and an optional `gate(runner, ctx)`.
  They used to say "write the workflow's own runner inside the same file".
- **Generation writes whole modules.** The prompt no longer prescribes `write_file` for the first
  `runner.py` chunk and `append_file` for each following chunk of 60 to 80 lines. It asks for one
  `write_file` call per module, `runner.py` last, so an interrupted generation leaves whole
  modules on disk.
- **`show_workflow_template()` returns the package.** Its result has `files` (path to source, seven
  files) and `write_order` in place of one 623-line `source`. `describe_runner_pattern()` returns
  the layout as `package_layout` and `phase_module_interface`, and lists `CodePlanRunner` under
  `api_references` instead of offering two large built-in runners as `reference_implementations`.
- **Validation checks the layout, and only warns.** Every validation reports a `layout` category
  that is `pass` or `warning`, never `fail`. The warnings name a declared phase with no module of
  its own, phase prompts, transition-tool factories and gates left in `runner.py`, `runner.py`
  over 600 lines, and any file over 800 with its largest definitions. There is one mode and no
  setting for it. A layout finding cannot fail a report, override an approval or block
  publication; `runner.py` is still required, and its absence is still an error.
- **Nothing that already works changes.** The loader, the checkpoint format and the phase
  lifecycle are untouched. A hand-written or already-published workflow that keeps everything in
  `runner.py` loads, runs and validates as before, with layout warnings added to its report.

### Changed — create_workflow's prompts and tools agree (PRD-273)

- **One definition of each phase prompt.** `create_workflow/prompts.py` holds every phase prompt.
  The plugin declares each one as its phase's `system_prompt_override` and the runner sends the
  same string. The plugin used to carry a second copy that had drifted: it told the author to call
  `mark_generation_complete(summary, path)`, a signature the tool does not have.
- **A prompt names the tools its phase carries, and no others.** `create_workflow/toolsets.py`
  builds each phase's tool list, and a test compares it with the prompt for every phase.
- **The package self-check is offered where files exist.** `validate_workflow_cache_contract()`
  moved from the design phase, where no file exists, to the generation phase, which did not have
  it. It takes no path now: it checks the run's own pending package, with the settings the
  validation phase uses.
- **Generation can revise.** New package-scoped tools `list_files()`,
  `replace_in_file(path, old, new, replace_all=false)` and `delete_file(path)`. A repair changes the
  part of a file that is wrong instead of rewriting the file, and an obsolete module is deleted
  rather than published. `runner.py` cannot be deleted. Each tool is refused outside the run's
  own package and after the run stops owning it.
- **One runner template.** `show_workflow_template()` returns the custom-runner workflow.
  `show_example_workflow()` returned the same 27,000 characters by default; it now returns only
  the declarative fallback and takes no `style` argument.
- **agenthicc's documentation and source tools can be called while authoring.** The design and
  generation prompts named `inspect_agenthicc_source()` and its four siblings, but an authoring
  turn offers only the tools in its list and they were not in it. They are now.
- **The session tools are selected by name.** `make_session_tools(snapshot)` replaces a
  `[-2:]` slice of the inspection list; `make_inspection_tools()` takes no argument.

### Changed — the retries of a provider request are one live line and one row (PRD-277)

- **One line while it lasts.** A turn that hit a rate limit used to print a three-line
  `Network issue · retry 7/10` notice for each transport retry and a `Provider step failed;
  retrying (k/N)` row for each provider-step retry inside it: about 240 lines for ten attempts.
  The episode is now one row under the transcript that updates in place,
  `⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 · next try in 1m 12s`. The wait counts
  down, a ring turns while the request is out, and `4 quick retries` counts the provider-step
  retries of the attempt. The status line's state segment reads `Retrying`; it no longer carries
  `Retrying (2/5) in 8s`.
- **One row after.** `⟳ Rate limited by openai · recovered after 3 retries (2m 41s)`,
  `· gave up after 10 attempts (17m 15s, 121 requests)` or `· stopped by you after 4 retries`.
  One retry that worked in under five seconds leaves no row. `/details verbose`, and Enter on the
  episode in the transcript view, list each attempt with its time, HTTP status, wait and quick
  retries, and the provider's message once.
- **It says what it is.** The heading comes from the HTTP status and the failure kinds: a 429 is
  `Rate limited`, a 5xx `overloaded`, a timeout `did not answer in time`. `Network issue` heads a
  connection error and nothing else.
- **The final count is the episode's.** `Rate limited by openai; retried 10 times.` counted only
  the transport retries. A failure that was retried first now reads `Rate limited by openai; gave
  up after 10 attempts over 17m 15s (121 requests).`, for any failure kind, counted from the same
  events as the row above it. The action line is unchanged.
- **No fragment of the provider's message.** The message stored on a retry event was cut at the
  first quote character, so `"You've exceeded your quota"` was stored as `You`. It is now taken
  whole (240 characters, then an ellipsis), and a one-word message is never shown.
- **Every transcript folds the same way.** A resumed session's replay, the transcript view, the
  fullscreen pane and the agents hub's transcript show the episode's row; the hub's peek panel
  adds a `retry` line and its Activity column shows where a running session's episode stands. A
  subagent worker's retry shows on its own panel row. A log written by an older release folds
  too, because folding happens when a transcript is drawn; its stored failure message keeps the
  old count, and the row above it states the attempts and requests.
- **Without animation.** With `reduced_motion` or `screen_reader` the line has no ring, no
  countdown and no quick-retry count. It ends in `next try at 10:21:13 AM` and changes only when
  the attempt does; a screen reader hears each attempt once.
- **The events are unchanged.** `network_retry`, `provider_recovery_retry` and the provider-step
  `system` text are still written one per retry, with the payloads they had, and the kernel still
  receives `TransportRetryScheduled` and `ProviderRecoveryRetryScheduled`. Headless and background
  output emit what they emitted; the failure message they carry is the corrected one.
- **For extension authors.** `ConversationStore.begin_retry` now takes `cause=` (a
  `tui.retry_episode.RetryCause`), `provider=` and `status_code=`, `RetryNotice` carries them with
  `quick_retries` and `next_try_at`, and the notice lasts until `end_retry()` instead of ending
  with its countdown. `tui.activity.retry_text` is removed. `failure_copy(retries=)` is replaced
  by `failure_copy(gave_up=)`. `network_retry` and `provider_recovery_retry` no longer have
  scrollback renderers; `retry_episode` does.

### Changed — `goal_flow` no longer gives up on an agent that is working (PRD-275)

- **Working attempts have their own budget.** A phase attempt in which the agent ran a tool or
  changed a file, and then ended without the phase's transition tool, is continued with "Continue
  the work…" and no longer uses one of the five attempts. It has a separate budget of fifteen. An
  attempt in which the agent only talked still counts against the five.
- **`max_phase_attempts`** in `[workflows.goal_flow]` sets the budget (default 5, at most 20).
- **A question before giving up.** In an interactive session `goal_flow` asks whether to keep
  trying, skip the goal, or stop. Unattended sessions and unanswered questions pause as before.
- **The stop reason says how far the run got** (`…; goals: 3 verified, 1 active, 2 pending`).

### Fixed — resuming a workflow no longer loses or repeats work silently (PRD-279)

- **Every built-in workflow is resumed by the recovery gate.** `nox -s workflow_recovery` now
  starts each built-in with a scripted model, stops it after its first phase, and resumes it from
  the checkpoint on disk. A new built-in is picked up from the registry.
- **`parallel_code_plan` can be resumed.** Its checkpoint was written as a plain `code_plan`
  context: a resume in the first phase raised `TypeError`, and a later one was refused with
  `checkpoint_phase_mismatch`. A workflow's own codec now encodes a context that subclasses a
  framework context, and each boundary checkpoint names the phase a resume enters.
- **A failed checkpoint write no longer ends the run.** The write is tried once more. If it still
  fails, the run pauses on the last checkpoint that was saved, and the transcript says which phase
  and time `/workflow resume` continues from. Only a run with no checkpoint at all fails.
- **A terminal left running by an earlier process is announced with what became of it.** If its
  process is still running, the agent is given its pid and may stop it with `stop_terminal`, which
  signals it only while it is provably the process that terminal started. If it is gone, the agent
  gets the last recorded output. Nothing is stopped at resume, and an orphan stays news until the
  agent has been told, however many restarts that takes.
- **An interrupted subagent pool is announced once, as a pool.** The notice names the workers
  that finished and those that did not. Nothing is run again; a phase that owned the pool cannot
  transition until it has collected it, and the refusal says the pool was interrupted.
- **Counters that must survive a resume.** `WorkflowRunHandle.phase_counter()` and
  `set_phase_counter()` keep a counter of the current phase in the checkpoint.
- **The guide says what a resume restores**, restarts and does not restore.

### Added — the reasoning effort beside the model (PRD-278)

- **An effort indicator.** The status line, the welcome banner and the screen-reader status
  show the session's resolved reasoning effort after the model (`opus-4.8 · high`) when one is
  in force. It is hidden when the effort is unset or `none`, uses the warning tone for `xhigh`
  and `max`, and updates as soon as `/effort` changes it.

### Fixed — a workflow that gives up now says why (PRD-274)

- **A durable stop message.** When a workflow's runner returns a failed state (for example a
  phase used all its attempts without its transition tool being called), the transcript now ends
  with an error row naming the workflow, the phase, the reason and the resume command. It used to
  end with the agent's own text and a two-second notice.
- **A truthful pause notice.** It no longer says "non-retryable provider error … fix the
  provider/model configuration" when no provider error occurred.
- **Visible retries.** `goal_flow` shows each retried attempt (`⟳ implement: attempt 3 of 5; …`).

### Removed — code no session could reach (ARCH-01)

- **Unreachable modules.** `tools/tui_screenshot.py` (a tool no tool list offered), the S3 and
  Pyodide filesystem backends with the router that would have selected them (nothing installed
  it; filesystem tools always use the local backend built from the workspace policy), and the
  unused `tui/menu.py` and `tui/reactive.py`. No tool, command, workflow, event or configuration
  key changed.
- **Unreferenced functions.** Twenty-three functions and methods with no caller, test or
  documentation.
- **`coverage.json`** is no longer tracked.

### Changed — a backgrounded command tells the agent it will be notified (PRD-270)

- **The receipt states the contract.** The result of a `background: true` call and the receipt of a
  command moved with Ctrl+B now carry `completion_notice` and a `message`. Where a notice will
  arrive, the message tells the agent its turn is not blocked and not to call `wait_terminal`,
  sleep or poll. The Ctrl+B receipt used to say "Use wait_terminal"; it no longer does. Where no
  notice can arrive (a headless run, a background worker, a subagent worker), the receipt says so.
- **A workflow phase is told too.** A phase turn's notice source left terminals out, so a phase
  agent that backgrounded a command was never told it ended. It is now told at its next tool
  boundary, once.

### Added — reasoning effort for the session: `--effort`, `/effort`, `[execution] effort` (PRD-267)

- **`--effort LEVEL` and `/effort`.** The ladder is `none`, `minimal`, `low`, `medium`, `high`,
  `xhigh`, `max`; `custom:<string>` (`/effort custom <string>`) sends a provider-specific string as
  written (1-64 characters of `A-Za-z0-9._:-`, refused with one line otherwise). `--effort` is a
  per-process default and wins over `/effort`, which wins over `[execution] effort`; with none of
  them set no `reasoning_effort` is sent, as before. `/effort` shows the value in use, where it
  came from and the ladder; `/effort LEVEL` applies from the next turn.
- **Only `/effort save` writes the configuration.** It saves the value in use as `[execution] effort`
  and says which value and file. `--effort` and `/effort LEVEL` never write.
- **`--set execution.effort=...` now works.** It used to be accepted and silently dropped.
- **A detached session keeps `--effort`** across `agents resume` and `agents retry`, for `--goal --detach`
  and `run --background`. `/background` carries the flag, not a value set with `/effort`.
- **`max` is now a valid subagent effort** (`effort:` in a definition, `[subagents] default_effort`, the
  tool's `effort` argument; the tool's schema enum gains it). Subagents still resolve their own effort
  and never inherit the session's. The three separate six-value lists became one ordered ladder.
- **Compaction sends the session's effort too** (the turn runner, background workers and `/compact`).

### Added — `/model` completes the models an endpoint serves (PRD-266)

- **Type `/model ` and the composer completes the model ids your endpoint serves.** For a
  profile (or the active provider with a `base_url`), the models come from
  `GET {base_url}/models`, fetched lazily and in the background with that profile's own
  credential, cached for the session and for 24 hours in `~/.agenthicc/model_catalog.json`.
  `Tab` places `/model PROFILE model-id` in the composer and switches nothing. When an
  endpoint cannot be listed you get one note per profile and the built-in list, never a dialog.
- **`/model MODEL-ID`, `/model refresh [profile|all]` and `/model cache`.** A bare model id
  switches to the one profile serving it, or asks which when several do. `refresh` fetches the
  lists again; `cache` reports their age and size. `refresh`, `cache` and `all` are never model ids.
- **Fixed: `/model PROFILE model-id` ignored the model.** A model typed after a profile name was
  dropped and the profile's own model ran. It now runs the model you named on that profile's
  endpoint and key. The picker's own rows are unchanged.
- **Fixed: a picker did not refresh when its data arrived late.** It re-asked its trigger only
  when the typed text changed, so rows that came from a background fetch stayed hidden until
  the next key. It now re-asks when the fetch ends and keeps the highlighted row.

### Added — deleting saved sessions in the agents hub

- **`Ctrl+X` on a saved session in the History tab deletes it.** The saved sessions the hub
  lists (the old `sessions list`) had no delete at all; only background agents did. It asks
  `Permanently delete <name>? Cannot be undone.` first, because there is no trash for a
  foreground session. It removes the session's entry in both session indexes, its event log,
  its directory and its session-service log, and refuses a session that is open in this
  terminal or another one. The index entry goes first, so a failure part-way leaves unlisted
  files and never a listed session with no data. Ctrl+X on an agent is unchanged: recoverable
  trash, no confirmation.

### Fixed — agents hub attach and `/bg`

- **Switching agents no longer cancels the work of the session you leave.** Enter on a
  hub row inside a session closed it whenever no turn was streaming, so a workflow
  between phases came back paused with the agent Idle (`Product discovery 1/11 paused`),
  and a parent waiting on subagents cancelled all of them. The switch is now refused,
  with the reason, while a turn or a running workflow is active, messages are queued, an
  approval is open, or subagents are working or unread. A paused workflow does not block.
- **`Unable to open foreground session …: TimeoutError` is gone for a slow start.** The
  hosted runtime's three 20 s deadlines all started when it published its endpoint, so
  the session's own build used them up (an empty session takes about 8 s on an idle
  host). The first-controller window now opens when the session is ready, the controller
  waits on silence (the runtime reports `starting` every 2 s; 30 s of silence is a
  failure), the handshake allows 15 s, and a runtime that never publishes is stopped.
  Failures are `HostedStartupError` with a cause, never a bare `TimeoutError`, and a
  switch whose target cannot open reopens the original session instead of ending the
  process.
- **Background terminals work in a hosted session.** `run_bash` with `background`,
  `wait_terminal` and Ctrl+B answered `background terminals are unavailable in this
  execution context` for an agent opened from the agents hub or attached with `agenthicc
  attach` (the agent then fell back to synchronous runs). The runtime started its
  controller server before it built the session, so the controller's connection
  handlers, and every turn they started, ran in a context with no terminal manager. They
  now run in the session's context.
- **`/bg` opens the agents hub** with the new agent selected after a hosted session
  detaches, as it already did for a terminal-owned session, instead of returning to the
  shell. `agenthicc attach` followed by `/bg` returns to the hub.

### Changed — MCP works out of the box, or says exactly why not (MCP-01)

- **Breaking.** `lauren-mcp[http,ws]` is now a base dependency and the `mcp` extra is
  removed (`pip install 'agenthicc[mcp]'` no longer exists). The `lauren-ai[mcp]` pin it
  carried is gone with it; nothing in agenthicc imports it.
- A missing, broken or too-old MCP client is no longer a bare "unavailable". The
  transcript notice names the cause and, in its body, the command that installs the
  client into the interpreter running agenthicc. It is written once per startup, not
  once per server.
- `agenthicc mcp doctor` checks the client first and exits non-zero when it is unusable;
  `mcp list --json` and `/mcp status` carry `client_available`, `reason` and `fix`; the
  status line shows `mcp ✗` while an enabled server is `failed` or `needs_auth`.
- The bridge calls the real client's signatures: `call_tool(name, arguments)` takes no
  call id, and the stdio launch passes `cwd` and `env` without a `TypeError` fallback
  that could start the child with the parent's whole environment.
- CI now imports the real client, and `agenthicc.tools.mcp` is type-checked against
  its types (the mypy `ignore_missing_imports` override is removed).
- `tui.first_prompt.modules` budget raised from 377 to 400: `main` already measured 380
  with the same environment, so this change does not move it.

### Added — agents message across pools and sessions (COMM-04, COMM-05)

- A subagent can message a worker of a related pool (a sibling, an ancestor or a
  descendant pool of the same conversation) with `send_peer_message("pool/worker", …)`,
  and `list_reachable_workers` returns the addresses. Refusals name their rule.
- Every session's agent is now offered `list_sessions` and `message_session`, which
  reach the other running background sessions of the project. **This changes the
  default tool surface.** `message_session` asks first in Safe mode and is withheld in
  Plan mode; a message never starts a finished session, is read by the receiver as
  untrusted context, and cannot loop (an origin chain, capped at four sessions).
  Set `[sessions] agent_messaging = false` to remove both tools.

### Changed — non-blocking subagents (SUBAGENT-16)

- **Breaking.** Direct terminal turns spawn in the background by default.
  Set `subagents.spawn_mode = "foreground"` to wait for results. The new setting
  replaces `subagents.background_enabled` and the tool schema drops its
  `background` argument.
- An idle terminal turn can wake on a completion or question. Active turns
  receive notices at a tool boundary. The journal and reconciler recover
  missed wakes, and Esc pauses automatic wakes until the next submission.

### Added — workflow composition

- Agents can call an eligible workflow and receive its result in the calling
  frame. Workers can run eligible workflows in isolated worktrees.
- `/workflow stack`, `/catalog`, and `/reload report` expose the current frame,
  model capabilities, and extension diagnostics.
- **Breaking.** Use `/workflow reset` to clear a workflow selection.
  `/workflow` now shows the stack.
- **Fixed.** Compatible checkpoints saved before workflow stacks can resume
  at the saved phase and upgrade to the current format on save.

### Changed — workflow authoring

- Use `/workflow call create_workflow <intent>` or the agent's
  `enter_workflow` tool for workflow authoring. The session publishes and
  reloads the validated package before returning, or keeps it pending under
  the stage-only policy.
- **Breaking.** The bundled `$create-workflow` skill has been retired.
  Startup removes unchanged seeded copies and reports edited copies it
  leaves in place.

### Changed — tool authoring

- **Breaking.** `create_tools` replaces `make_agenthicc_tool` and the seeded
  `$create-tools` skill. Start a new run with
  `/workflow call create_tools <intent>`. It validates and publishes the set
  together, then reloads it before the parent resumes.

### Added — long subagent output goes to a file

- **A cut-off reply is saved.** When a worker's reply stops at the output-token
  limit, the partial text is written to
  `.agenthicc/subagent-output/<pool id>/<task id>-attempt<N>.md` under the parent
  session's workspace root (never in a worker's git worktree). The failure names
  the path and `SubagentResult.output_file` carries it. The worker still fails: an
  incomplete reply is not a result. The directory is self-ignoring (`.gitignore`
  with `*`), saving is skipped if the path would leave the workspace, and a failed
  save never changes the failure.
- **Workers are told to use a file for long output.** A worker with a write tool
  gets a `## LONG OUTPUT` section naming its reply limit: content too long for one
  reply is written to a file, checked, and returned by path, even when the task asks
  for full or verbatim content.

### Removed — subagents have no limits

A subagent pool died after ten minutes, and eight of its nine workers ran out of
turns or budget, because pools and worker types capped what a worker could do.
Subagents now run until they finish.

- **No turn limit.** `SubagentTypeSpec.max_turns` is gone, so no built-in or plugin
  type is capped (`explorer` 15, `planner` 10, `reviewer` 10, `verifier` 12 and
  `researcher` 8 were), and the session's `max_agent_turns` no longer applies to
  workers. A worker's reply is still bounded by the output-token limit and ends as
  `output_truncated`.
- **No pool budget.** `subagents.max_tool_calls`, `subagents.max_iterations`,
  `subagents.max_total_time_s`, `subagents.max_budget`, `subagents.on_budget_exceeded`
  and the `budget` argument of `spawn_subagents` are removed. A config that still
  sets one is refused at load and names the key. `SubagentPool` takes none of them,
  `budget_exceeded()` and the `max_*_exceeded` stop reasons are gone, and a pool is
  stopped only on purpose.
- **Usage is still reported.** `subagents/budget.py` is now `subagents/usage.py`
  and keeps only `PoolUsage`, `pool_usage`, `worker_usage` and `worker_run_id`. The
  spawn result and `SubagentPoolCompleted` carry `usage`; `budget` and
  `budget_exceeded_reason` are gone, and the panel no longer shows a cost budget.
- **No `stopped` pool status.** Nothing writes `subagent_pool_stopped` any more, so
  journal folding, background notices and `collect_subagent_results` report only
  `completed`, `cancelled` and `interrupted`.
- Still bounded on purpose: `max_workers`, `max_concurrent`, `max_tasks`,
  `max_active_pools`, `max_depth`, and the per-call `timeout_s` (default one hour).

### Changed — `make_book` chapters speak to the reader as "you"

- **One shared voice.** The new `agenthicc.workflows.make_book.voice` module owns the
  prose style for the whole workflow. The `chapter` phase and the preface written by
  `front_matter` now follow the full guide: the reader is addressed directly as "you"
  and "your" in every section (technical ones included), conjunctions, transitions and
  conversational connectives are used far more densely, sentences are compound and
  complex rather than runs of short declaratives, and each paragraph picks up the
  previous one's thought. The chapter agent revises its own file against the guide
  before it confirms the chapter.
- **Guardrails against padding.** Every added clause must carry an idea; connectives
  must state a true relationship; hedges are kept for points the research leaves open;
  "Furthermore", "Moreover", "Additionally" and "In fact" are capped at once or twice
  per chapter. Headings, code, equations, tables, captions and citations are outside
  the voice.
- **Editing phases keep the voice.** `layout_review`, `final_layout_review` and
  `compile` carry a prose-preservation guard so a layout or build fix cannot condense
  a paragraph or remove its second person.
- **Instructions that fought the voice are gone.** The chapter prompt no longer bans
  "Furthermore"/"Moreover"/"Additionally" and "any formulaic transition", asks for
  "dense, precise prose" and "short, scannable sections", or addresses a "specialist
  colleague"; its two requirements numbered 6 are now 6 and 7. The declarative
  `PhaseSpec` skeleton carries the same shared text. The workflow's phases, tools,
  transition gates and checkpoint format are unchanged.

### Changed — a blank line before each heading in the agents hub

- Each group heading in the hub list (`Running`, `Queued`, …) after the first is now
  preceded by a blank line, so a group no longer runs into the one above it; the
  first heading stays directly under the tab bar. The blank line is a row of its own,
  which keeps scrolling and the selection in view correct with several headings on
  screen. It cannot be selected or clicked, and screen readers and the plain
  `agenthicc agents` listing do not get it.

### Changed — `/background` says what is happening

- **While it waits.** When `/background`, `/bg` or `/detach` is typed while a tool
  call runs, a blinking blue `●` under the call reads
  `Backgrounding after tool call ends…` (it replaces the status-line notice). The
  dot holds still under `reduced_motion` and for screen readers, who are told once.
- **Once it has happened.** The transcript ends with
  `● Successfully backgrounded · 6b9f7614-8ca (running)` instead of `✗ cancelled`.
  Handing a session over cancels the foreground turn, which used to be reported as
  a cancelled (and, in a workflow, paused) run. That turn now closes as ordinary
  work, with no error row, no `Interrupted after …` row and no `Workflow paused`
  notice; the workflow run is recorded exactly as before, so the background worker
  resumes from the same checkpoint. The confirmation comes after the turn's own
  closing rows.

### Fixed — `ui_ux_pro_max` no longer dies with `ValueError: tuple.index(x): x not in tuple`

- **One route profile, one vocabulary.** Four places disagreed about what an
  unknown `route_profile` meant: the transition decision compared the raw value
  and sent an unrecognised profile to `TARGETED_DESIGN_RESEARCH`, while the
  phase tuple resolved it to `broad`, which does not define that phase. The
  resulting `phases.index(...)` raised the bare `ValueError`, which the TUI
  showed as `ValueError: tuple.index(x): x not in tuple` and gave no way to
  recover. `normalise_route_profile()` is now the single normaliser (alias
  table, case-fold, separator rewrite, `broad` default with a fallback flag),
  and both the transition and the phase tuple read its output, so the two can
  no longer disagree.
- **A legacy checkpoint no longer breaks the resume.** The recorded session
  checkpoints carry `route_profile: ""`; restoring one used to raise, the
  checkpoint decoder swallowed the error and returned `None`, and the run lost
  its cursor. An empty, missing or unrecognised profile now restores as `broad`;
  only a wrong *type* is rejected, and a checkpoint is always written back with
  a canonical value.
- **The failure is actionable.** A genuine topology mismatch raises a typed
  `PhaseTopologyError` naming the workflow, the phase, the active profile and
  the phases that profile schedules, classified as a `configuration` failure
  instead of a generic `ValueError`.
- **A fallback says so.** `/workflow status` reports
  `route profile fell back to broad (source=…, value=…)` for the rest of the run,
  so a resumed run explains itself instead of silently changing plan.
- `complete_product_discovery` now names `details["scope"]` as the routing key
  in its docstring and phase prompt, and accepts `classification`,
  `route_profile` and `profile` as input spellings, so the observed
  `{"classification": "broad"}` payload routes as `broad`.

### Fixed — the window title and taskbar progress no longer blank the screen

- **Control sequences bypass the live block's text proxy.** While the live block
  runs, `sys.stdout` is a Rich proxy that prints what it is given as text and
  strips control characters, including the BEL that ends a title, progress or
  notification sequence. The terminal title was therefore written unterminated,
  and a terminal or emulator reads everything after an open `OSC 2` as part of
  the title: the screen went blank. Title, progress and notification sequences
  now go to the stream underneath (`terminal_stream()`), on POSIX and Windows.

### Added — motion, feedback and terminal integration (TUX-10)

- **A status line that says what is happening.** The state segment reads
  `Reading src/app.py`, `Running npm test`, `Editing …`, `Working with 2 agents`,
  `Retrying (2/5) in 8s` or `◆ Waiting for you · approve a command` instead of an
  internal tool name, with the elapsed time after 3 s and `↓ 2.1k tokens`
  after 10 s. The turning flower and the bold letter over `Thinking` stay, and
  `reduced_motion` shows two identical frames half a second apart.
- **Turn-end rows that say what the turn did.** `✾ Worked for 1m 12s | 10:20 AM`
  gains `└ 6 tools · edited 3 files +34 −8`; an interrupted turn reads
  `✾ Interrupted after 22s` with `nothing was changed` when no write succeeded,
  a failed one `✾ Stopped after 8s`, and a quick answer has no row.
- **The terminal knows.** When it is unfocused, one notification (OSC 9, OSC 777
  or the bell, `[ui] notify`) when a request over 10 s ends, fails or needs an
  approval; the window title (`✿ fix flaky test · agenthicc`, restored on exit,
  `[ui] window_title`); and OSC 9;4 taskbar progress in Windows Terminal, ConEmu
  and Ghostty, determinate only when a compaction reports measured progress.
- **Clickable paths.** Paths in tool rows, diff headers, notices and the
  transcript view, and URLs in the assistant's text, are OSC 8 links
  (`[ui] hyperlinks`, `editor_links = "vscode" | "cursor" | "idea" | "zed"`).
- **`/shortcuts` and `?`.** One page of every key in every context, generated
  from the key map, saying which are yours (`composer.shortcuts`).

### Changed

- The background attention router no longer sets the window title; the title
  adds `(2)` when other sessions need you. `_emit_terminal_notification` is
  replaced by `tui.notifications.NotificationSink`.

### Added — navigation (TUX-09)

- **A transcript view.** `Ctrl+T` (also while a turn runs), `/history`, `/logs`
  and `/rewind` open one full-screen view over the session log, entered from
  the composer so the prompt is exactly as it was when `q` returns. It draws
  every event with the scrollback's own renderers, numbers the user turns,
  jumps with `[`/`]` (turns) and `{`/`}` (failures), expands a tool call to its
  stored output with Enter, searches (`/`, `n`, `N`; case-insensitive unless
  the query has capitals; on a worker thread, so a 100 MB log never stalls the
  keys), copies an item with `y` (OSC 52, or the system clipboard where the
  terminal cannot take it) and opens it in `$PAGER` with `e`. A decision
  dialog's `Ctrl+T` opens its full arguments or diff here, and `Esc` returns to
  the dialog. Text is wrapped, never cut with an ellipsis, and a long pasted
  prompt expands with Enter.
- **A fullscreen layout.** `[ui] layout = "fullscreen"` or `/fullscreen` runs
  the session in the alternate screen: a scrolling transcript pane over the
  docked composer and status line. PgUp/PgDn, Shift+↑/↓ and the wheel scroll
  it; scrolling up shows `↓ N new · End to follow`. Leaving prints the
  conversation to the normal screen in compact form. `screen_reader` forces
  `inline`.
- **`/rewind`.** Pick a user turn, then "Edit and resend from here" forks the
  conversation (the log and the model's memory up to that turn) into a new
  session with the prompt in the composer. The original session is never
  changed, and files are not restored.

### Removed — navigation (TUX-09)

- `TranscriptHistoryOverlay` and the `/logs` pager (`LogTailOverlay`,
  `diagnostics.log_tail`): the transcript view replaces both. The dialog's own
  scrolling details body (`Dialog.showing_details`) is gone too; `Ctrl+T`
  opens the transcript view. `Ctrl+T` can no longer be a keybindings `leader`.

### Changed — selections have no background

- **A selected row is the accent bar and bold text.** The answer form and the
  `ask_user` options, the agents hub list, dialogs, the `/` `@` and Ctrl+P
  pickers, `/help`, `/history`, the registry lists, the subagent panel and the
  theme picker no longer draw a background behind the selected row. Reverse video
  is gone from the `/config` menu and the hub's confirm choices too (the focused
  row is bold in the accent colour). The `accent_bg` theme token is removed.

### Changed — a message typed during a turn reaches the model during it

- **Enter now sends into the running turn.** A message typed while a turn runs
  waited for the turn to end, which for a long turn or a workflow run meant it
  sat unread for minutes or hours. Now the running turn takes it at its next
  tool call, one message per call in the order typed (the queue row says
  `at next tool`), and if the turn ends first the rest is sent as the next turn.
  This holds for a direct reply and for every workflow. Commands and skills
  (`/…`, `$…`) are routed locally, so they still wait for the end of the turn.
- **One key fewer.** `Alt+Enter` / `Ctrl+Enter` used to be "interject" while a
  turn ran; Enter does that now, so they are a line break in every state and the
  `composer.interject` action, its footer hint, `SendMessageCommand.interject`
  and `QueuedMessage.interject` are gone (`claim_interjection` is
  `claim_message`).
- **One blank line, never two.** The scrollback prints a blank line only when the
  previous output was not one, so a block's trailing blank, the gap owed before
  the next block and the blank an event with nothing to show opened can no longer
  stack up after `✾ Worked for …`.
- **A real terminal's size wins over a stale `COLUMNS` / `LINES`.** Rich takes
  those variables over the terminal's own answer, so a shell that had exported
  them made the TUI wrap for one width and draw at another (cut lines, a live
  block repainted over itself). On a terminal they are now ignored. `/status`
  gained a `Terminal` row (the size the terminal reports, `TERM`, tmux or screen,
  and a `$COLUMNS` that disagrees) to compare with output that looks cut off.

### Fixed — the agents hub no longer cuts text off

- **Answer form.** A long option (`A — One screen, interleaved (recommended): the
  shell stays l…`) was cut at the panel's edge. Options now wrap under their own
  text with the highlight on every row, and a short terminal scrolls the options
  around the cursor (`↑ 3 more`, `↓ 2 more`) instead of pushing the hint and
  footer off screen.
- **Transcript.** The hub's transcript showed the first line of each reply, cut
  at 240 characters, and tool calls the same way. A reply now keeps its
  paragraphs (up to 8,000 characters) and tool calls their summary and first
  output line; each entry wraps under its role and an entry beyond 40 lines ends
  in `… N more lines`.
- **Requests and details.** The command in an approval request was flattened to
  one line and cut at 240 characters. It now keeps its lines, wraps, and the
  detail view shows it whole (up to 4,000 characters). Errors, the latest
  activity, the receipt, change stats, attempts, the status notice, the empty
  state and the help screen's descriptions wrap the same way. A capped block says
  how many lines it left out; nothing is cut without a marker.

### Changed — compaction in the transcript

- **A quieter compaction indicator.** While the conversation is compacted, a
  row under the transcript reads `◜ Refreshing context · 2s`: a ring that turns
  once a second in the theme's accent colour and a time that moves every
  second. It replaces the `Compacting` word in the status line and the
  `⎋ Compacting conversation…` line in the scrollback. The ring rests as `◌`
  under `reduced_motion` and `screen_reader`. When the compaction ends the row
  gives way to `✓ Context refreshed · 849 tokens · 3s`, or to
  `✗ Context refresh failed · 3s` with the reason underneath. A thin bar
  appears under the row only for a history long enough to be summarised in
  several model calls, and follows the calls that have really finished; a
  compaction that is one call shows the spinner alone. The `compaction_status`
  event gained `elapsed_s` and `label`; the compactor no longer appends
  `system` text events, and `/compact` no longer repeats the outcome as a
  status-line notice.

### Changed — agents experience (AGX series)

- **CLI start-up (AGX-01).** Built-in commands are declared in
  `src/agenthicc/cli/manifest.py`; an invocation imports only the command it
  runs instead of every command module, and help and "unknown command" errors
  import none. `agenthicc agents --json` loads 169 modules instead of 457,
  `agenthicc --help` 111 instead of 211. The `kernel` and `background` packages
  resolve their public names lazily, MCP server configuration moved to
  `agenthicc.tools.mcp_server_config` so reading configuration no longer
  imports the MCP client, and `--version` reads package metadata only when it
  is requested. `/background`, `/bg` and `/detach` are now ordinary built-in
  commands intercepted by `TUISession`, instead of being patched in when the
  background CLI module was imported. A project CLI plugin that shadows a user
  plugin now actually produces the shadowing warning.
- **Interactive start-up (AGX-02).** The TUI draws its first frame without
  lauren-ai, the OS keyring or Rich's emoji table: 363 modules instead of 665,
  and about 60% less CPU before the prompt accepts input. The provider config,
  runner and the conversation-journal fold now run in an `agent_runtime`
  phase on worker threads after the first frame; a message sent while it loads
  is queued with a "loading agent runtime" notice and runs once it is ready,
  and workflow and interrupted-turn recovery wait for it. Whether to show
  sponsored messages is decided off the event loop from a cached account tier
  (`~/.agenthicc/account-tier.json`, owner-only, no token material, fresh for a
  day), so an ordinary start never touches the keyring; `AuthClient.get_token()`
  also reads the keyring on a worker thread. Memory layers, the background
  inbox and the workspace file cache open their SQLite databases on first use;
  the agents hub prepares its inbox on a worker thread as it opens.
  `/startup` prints process start → first frame, first frame → agent runtime
  ready and the module count at the first frame. Extension discovery no longer
  fingerprints every session journal under `~/.agenthicc`, and the dead
  `agenthicc.cli.auth` module is gone.
- **Session index for the agents screen (AGX-03).** The background registry is
  read through a derived SQLite index, `~/.agenthicc/background/index.sqlite3`,
  instead of folding `events.jsonl` into memory: a fresh process shows its
  first page in milliseconds at 10,000 sessions, and status counts, filters and
  search are indexed queries. Search now also matches intent, labels and latest
  activity. The first open imports the old `projection-v1.json` snapshot and
  deletes it; when the index must be rebuilt from the log, the screen shows
  progress and recent sessions, and leaving it cancels the rebuild. The
  scheduler's capacity and queue checks read only active sessions. The
  `background.manager.projection_batch_size` setting is gone; a configuration
  that still sets it loads and the value is ignored.
- **Event-driven agents screen (AGX-04).** The agents screen no longer
  refreshes four times a second or runs maintenance on a five-second timer: it
  wakes when `events.jsonl`, the input inbox or the selected session's journal
  changes (inotify on Linux, kqueue on macOS/BSD, a stat fallback elsewhere)
  or when a worker process exits (`pidfd_open` on Linux), so an idle screen at
  10,000 sessions uses about 0.03% of a core, and a change made by another
  process appears within 200 ms (p95). Maintenance probes a worker only when it
  is first seen, exits, misses its heartbeat deadline or cannot be watched,
  reads only input-inbox files that changed, and dispatches the queue only when
  queued work exists and the registry changed; with nothing due it probes and
  writes nothing. `updated` events now carry only the changed fields (a
  single-field update is about 170 bytes instead of 1.7 KB), and existing
  full-record logs replay unchanged. Fixed along the way: flagging a stale
  heartbeat no longer counts as activity, so the flag no longer clears itself
  on the next pass; the Windows worker probe no longer calls `os.kill(pid, 0)`,
  which sends CTRL_C_EVENT there; and `background.stale_after_s` is now
  applied — every supervisor is built with `BackgroundSupervisor.from_settings()`,
  which also gives worker, parallel-plan and worktree-tool supervisors the
  configured cancel grace and wall timeout. `background.manager.refresh_interval_s`
  is now the stat interval used without native change notification, and
  `maintenance_interval_s` the probe interval for workers whose exit cannot be
  watched.
- **The agents hub (AGX-05, AGX-06, AGX-07).** One screen now shows every
  agent: `agenthicc agents` opens it full screen, and `/agents`, Ctrl+G or ← on
  an empty prompt open it over the conversation. It replaces the background
  manager, the `agents --run` goal-run screen, the `sessions list` selector and
  the `/inbox` overlay with four tabs — Running (active, queued, pinned and
  recently finished agents, goal runs with their workers nested), Needs you
  (pending approvals, questions and lost workers, oldest first), History
  (finished agents and saved sessions, newest first, read in windows as you
  scroll) and Library. Rows lead with the status in one vocabulary shared with
  `agenthicc agents list` (`◆ needs approval`, `⚠ worker lost`, `queued #3` …),
  drop columns rather than squeezing them as the terminal narrows, keep the
  selection on the same agent as the list changes, mark agents whose state
  changed since you last looked, and can be searched with words plus
  `status:`, `project:`, `agent:`, `label:` and `run:`. Space opens a peek
  panel with the exact pending request; Enter opens the detail view: the
  request card (`y`/`n` resolve exactly that inbox item), progress, a live
  redacted transcript tail, a worktree agent's diff summary, its attempts, and
  only the fields that have a value. `+` starts a new background agent.
  Attaching from inside a session switches to that agent and returns to your
  session when it ends; `/background` now hands the conversation off and opens
  the hub with the new agent selected. Workers record each agent's report
  line — the first sentence of its latest message, redacted — and its tokens
  and cost after each completed provider call, shown in the list and the
  detail header. The `jobs` command group moved under `agents`
  (`agents list`, `agents status`, `agents cancel`, …) and `jobs` is gone;
  `sessions list` on a terminal opens the History tab. `BackgroundManager`,
  `GoalRunManager`, `SessionManager` and `BackgroundInboxOverlay` are removed,
  `BackgroundManagerService` is now `AgentsService`, `BackgroundManagerSettings`
  is `AgentsHubSettings` (still configured under `[background.manager]`), and
  the store reads `BackgroundWindow`s with `query_window`, `select` and
  `count` instead of `BackgroundPage`s. The export redactor now also masks
  secret assignments such as `token=…`, `API_KEY: …` and `password = "…"`.
- **Subagent panel (AGX-08).** While a turn's subagents run, a panel under the
  prompt shows each worker's status, what it is doing now (its current tool and
  target, the approval it waits for or its latest message), how long it has run
  and its tokens; finished rows fold away after 30 seconds and failures stay
  until dismissed. Ctrl+O or `/subagents` focuses the panel, Enter opens a
  worker's transcript (←/→ for its siblings), and `x` stops one worker while
  the others and the turn go on. Transcripts are kept per worker under the
  session's `subagents/` directory, redacted and bounded to 2 MiB, and stay
  available after the turn and across resumes; the parent agent never reads
  them. A worker's approval prompt now names it, `o` opens its transcript and
  Esc denies only that call; background sessions record the requester in the
  inbox. In a session, the agents hub's Running tab lists the turn's workers.
  Fixed along the way: an answer to a worker's clarification question that
  arrived before the worker looked for it was lost, so the worker finished
  without it; and the pool's progress updates never reached signal
  subscribers, because it re-published the same mutated object. Backgrounding
  a running fan-out (the PRD's phase 2) is not implemented: the PRD gates it on
  its own replay-safety review.
- **Key bindings and accessibility (AGX-13).** Keys resolve to named actions
  from one registry, which also produces the footer hints, so hints can no
  longer advertise keys that do nothing (the old `R Retry`, `Esc Dismiss` and
  `Ctrl+L Clear` hints did). Bindings can be changed in
  `~/.agenthicc/keybindings.toml` and apply at once; `/keybindings` shows the
  effective bindings and `agenthicc keybindings edit` opens the file. The key
  decoder now knows Ctrl+A–Z, Alt combinations, modified arrows, Home and End,
  Delete, Insert, F1–F12, focus and mouse reports on POSIX and Windows;
  Ctrl+letters, Alt combinations and unknown escape sequences no longer arrive
  as Esc (which could pause a running turn). A new `[ui]` section adds
  `screen_reader` (no spinners or box drawing, state changes printed as
  sentences), `reduced_motion` (a static `●` instead of animation) and `mouse`
  (`auto`, `on`, `off`). The agents hub's keys use the same registry, in the
  `agents`, `agents.list`, `agents.peek` and `agents.detail` contexts, which
  inherit one another's actions so an operation such as stop works wherever an
  agent is selected; its footer hints and `?` help come from it.
- **TUI render pipeline (AGX-11).** The live block is no longer rebuilt and
  rewritten whole on every change. A frame scheduler merges redraw requests
  into at most one frame per `[behaviour] frame_interval_ms` (16 ms) while
  typing still echoes at once, and the spinner runs at 10 Hz instead of 20.
  Status and footer rows are rendered once per distinct row, and a new
  line-diffing writer rewrites only the rows that changed: a spinner frame is
  one row of about 50 bytes, and an idle TUI draws nothing. The prompt folds
  each line at the terminal width (continuation rows are indented under `❯`),
  re-folds only the line being edited, and shows at most
  `[behaviour] composer_max_rows` rows (12) around the cursor, with
  `↑ N more lines` / `↓ N more lines` for the rest — typing in a 10,000-character
  or 200-line prompt costs about 1 ms of CPU per frame instead of up to 83 ms.
  On terminals that report support for synchronized output (mode 2026), every
  frame is written atomically. `/perf` shows frame counts and render and
  write cost.
- **Agent-turn bookkeeping (AGX-12).** The session memory no longer copies the
  conversation on every provider step: `ensure_valid_and_persist()` returns
  before copying when the tool history is valid, and rollback snapshots keep
  message references instead of deep copies. On the 510-step `goal_flow`
  replay, full-history copies fall from 2,245 to 35 and validation scans from
  2,935 to 1,771, with byte-identical provider requests and journal records.

### Changed — the composer frame is yellow (TUX-01/TUX-02)

- New theme token `frame` draws the composer's frame: both rules, or the rounded
  box's corners and side edges. It is yellow, matching the welcome panel's
  border (`#8a6d00` in the light theme, where yellow would be unreadable on
  white; `#ffe066` in high-contrast). The title, mode badge and hint row keep
  their own tokens, and every other rule and border stays `subtle`.
- The `>` chevron of the prompt is `frame` too, in bold — in the composer and in
  the `/` and `@` pickers that repeat the prompt above their matches. It was
  `accent` before, so the panel's outline and its chevron now share one colour
  instead of two.

### Changed — the empty composer's placeholder is dimmed (TUX-02)

- The hint after the caret, `ask, or type / for commands, @ for files` (and its
  narrower forms), now renders in the `muted` token **plus** the `dim`
  attribute instead of `muted` alone, so an empty prompt reads as a hint rather
  than as content. Because `dim` is an attribute and not a colour, it still
  distinguishes the placeholder under `--theme no-color`; every colour remains a
  theme token (TUX-01).

### Changed — the start-up header, a pre-flight check and first-run help (TUX-03)

- The welcome panel is replaced by a three-line header: `◆ agenthicc 0.42.0`
  (with `what's new: /release-notes` after an upgrade), the model, provider and
  mode, and the directory with its git branch. The first run on a machine also
  shows the mascot once. `[ui] banner = "compact" | "full" | "off"` chooses how
  much of it prints. The panel's `No list` placeholder, its `Welcome back!`
  greeting and its fixed `/init` tip are gone.
- **Release notes are local.** The remote `changelog.json` fetch, its cache and
  `AGENTHICC_CHANGELOG_CACHE` are deleted. `/release-notes` pages the
  `CHANGELOG.md` that ships with the package: the installed version, everything
  since the last version you read, and unreleased work.
- **A pre-flight check** (`agenthicc.runners.preflight.check_session`) looks for
  a credential, a model, a writable workspace and the tools agenthicc uses,
  without a network call. A failed check prints one notice under the header
  (`No API key for anthropic. Set ANTHROPIC_API_KEY, or run /model to pick
  another provider.`); a prompt submitted while the credential check fails is
  not sent: the notice shows again, the prompt stays in the composer and
  `/model` runs. `/status` and `agenthicc config show` print the same findings.
- **First run in a directory.** A directory that is not a git repository and has
  no history with agenthicc, or the home directory, asks "Work in ~/Downloads?"
  once (Yes, Yes in Plan mode, Choose another directory…). The answer is stored
  per directory in `~/.agenthicc/trust.json`.
- **Composer suggestions.** The empty composer suggests `/init` when the
  repository has no `AGENTS.md`, `/resume` after an interrupted session,
  `N sessions need you · press ←`, or one of twenty tips that name a key from
  your key bindings or a command. Tab accepts a suggestion that is a command.
  `/resume` is new: it opens the agents hub's History tab.
- The command dispatcher passes every `CommandContext` field to a handler
  instead of a copied subset, so `/resume` and `/status` can reach the session.

### Changed — background questions have a five-minute deadline by default

- `[background] question_timeout_s` now defaults to `300` seconds instead of
  `0`. A hub/background agent's `ask_user` no longer waits indefinitely: after
  five minutes the agent continues with its safest stated assumption and the
  question stays in **Needs you** as `◆ answer late`, where a late answer still
  reaches it as the session's next message. Set
  `[background] question_timeout_s = 0` to restore the old unbounded wait. The
  foreground `[tools] question_timeout_s` is unchanged and still governs only
  the Questions overlay.

### Changed — required quality gates (PRD-250 WS-1)

- One CI workflow, `.github/workflows/ci.yml`, runs every gate — lint and
  format, mypy, the type ratchet, `llms_check`, a strict docs build, unit and
  integration tests on Python 3.11–3.13, E2E and performance tests, a Windows
  job for the lock, filesystem and terminal code, and branch-and-subprocess
  coverage — and ends in one aggregate **Required checks** job.
  `scripts/apply_branch_protection.sh` makes that check and code-owner review
  required on `main`; it is not applied automatically.
- Releases re-run that CI for the tagged commit, require the tag to name the
  package version, and check that the built wheel's `agenthicc --version`
  reports it. `agenthicc --version` now reads the installed distribution's
  version instead of a literal.
- `mypy src/agenthicc` is clean. Six bundled workflow runners that subclass
  `CodePlanRunner` carry a module-level `override` suppression with an owner
  (PRD-250 WS-4.2) and an expiry date that `type_audit` enforces.
- `scripts/type_audit.py` holds the baseline in both directions — a stale
  baseline fails until it is lowered with `--update` — rejects a pull request
  that raises a baseline value (`--baseline-ref`), and counts module-level
  `# mypy:` suppressions. The baseline was lowered to the measured debt, and
  `getattr` calls fell from 716 to 500 through typed access.
- Nox sessions run on the uv backend, so each tool runs at its declared
  version inside the session's virtualenv; previously a session could run a
  copy that happened to be on `PATH`, or none at all on a clean runner. The two
  `dev` dependency sets are one `dev` extra that also declares `twine` and the
  book/screenshot test dependency; core/extra duplicates were removed.
- Coverage measures branches and CLI/worker subprocesses, and the floor is
  `[tool.coverage.report] fail_under`. Pre-commit hooks run the project's own
  ruff, mypy, type ratchet and unit tests. `.github/CODEOWNERS` owns the
  quality baselines and gate definitions.
- Tests that start a fresh interpreter — a CLI command or a detached worker —
  take their wall-clock ceiling from `tests/cli_process.py`, and each test's
  `pytest-timeout` covers all of its waits. The 15- and 30-second ceilings they
  replace expired under traced coverage on a loaded host, and some longer
  ceilings could never apply under the 60-second default. The coverage session
  gives a test without its own mark three times that default, because tracing
  roughly triples CPU time.

### Fixed — verified defects (PRD-250 D-01–D-10)

- Project-memory SQLite connections are closed; fire-and-forget tasks are owned
  by a `SupervisedTasks` supervisor that logs failures and drains on shutdown;
  the kernel processor keeps no unbounded event list (use `add_sink`), rejects
  undeclared events with a published `KernelEventRejected`, counts dropped
  notifications, writes its log off the event loop, drains with
  `Queue.join()`, and stops after the events already emitted (cancelling
  `run()` now always stops it, including on Python 3.11); every store uses one
  fail-closed `InterProcessLock`; plugin
  dependencies are read statically so each plugin imports once; reactive
  subscriber failures are logged with the signal name and `Computed.dispose()`
  releases subscriptions; bugbear and async findings are fixed and the `B`,
  `ASYNC`, `RUF006` and `RUF100` rules are enabled.
- A workflow checkpoint now restores nested `design_tokens` losslessly, and the
  base reconstruct-site runner declares the re-entry hooks it calls.

### Security — trust gaps (PRD-250 S-01–S-03)

- Skill `` !`command` `` placeholders are never executed when a skill loads; the
  agent is asked to run each command through its command tool, where approvals,
  the mode ceiling and the sandbox apply.
- Every Python extension loader — tools, commands, workflows, modes, agents and
  CLI plugins — imports a project file only when `~/.agenthicc/trust.json`
  holds a record of its current SHA-256. Manage trust with `agenthicc trust
  list`, `add` and `revoke`. The old CLI-only trust manifest and audit file are
  removed.
- Settings that nothing read were deleted instead of left inert, including the
  `[api]`, `[hooks]` and `[storage]` sections, `[memory]`'s storage keys,
  `security.sandbox_mode` and most `[plugins]` keys; a test asserts every
  remaining field has a reader. The undeclared `execution.base_system_prompt`
  and mention-budget reads were removed.

### Added — hermetic cassette replay

- `run_headless_replay(..., hermetic=True)` replaces side-effecting built-in
  tools with schema-identical stubs inside the tool registry
  (`override_builtin_tools`, `hermetic_builtin_groups`) and owns a durable
  workflow handle, so a recorded `goal_flow` campaign replays as a regression
  test without running any recorded command.

### Added — session-scoped recurring `/loop` prompts (PRD-193)

- Added the interactive `/loop [interval] <prompt-or-registered-command>`
  scheduler with idle-safe dispatch, one pending iteration while busy, and no
  concurrent turns.
- Added `/loop status`, `/loop pause`, `/loop resume`, and `/loop stop`, with
  finite lifetime, bounded failure backoff, replacement, and explicit resume
  semantics after process restart.
- Persisted loop definitions under each session's `loop.json` with atomic
  owner-only writes; scheduled turns reuse the normal conversation,
  checkpoint, approval, permission, and security paths.
- Documented configuration, command syntax, session storage, troubleshooting,
  headless behavior, and operational limits across the README and MkDocs usage
  and reference pages.
- Added `/loops`, a table-based schedule-job manager with immediate run-now,
  owner-safe deletion, keyboard navigation, and delete confirmation.

### Changed — queued input during tool execution

- Ordinary messages queued while the agent is running are now delivered after
  the current tool batch completes, before the next model request. Queued slash
  commands and skills retain FIFO local routing when the run becomes idle.

### Documentation — repository map and improvement roadmap

- Rewrote the README, contributor/agent guidance, and MkDocs landing page to
  match the current Rich workspace, headless stdin runner, kernel, workflows,
  tools, and persistence layers.
- Added configuration, security, extensions, testing, CLI, storage, and
  contributor documentation, plus PRD-138 covering the remaining repository
  improvements and implementation/documentation drift.
- Marked the historical REST API and prompt-toolkit TUI references as planned
  or compatibility material until their source packages exist again.
- Added an evidence-backed current repository-state reference, refreshed
  PRD-138's baseline, reconciled the hook/executor adapter documentation, and
  added orphaned guides and references to the MkDocs navigation.

### Added — Configurable session memory budget

- `[execution] session_memory_max_tokens` (default 32000) sets the token budget of
  the session conversation memory (`ShortTermMemory`).  Settable from
  `agenthicc.toml` and the CLI (`--set execution.session_memory_max_tokens=N`), and
  honoured by both the interactive session and the workflow runners.

### Added — Conversation durability & resumable execution (PRD-129)

- **Phase 1 — idempotent tools.** A turn-scoped `IdempotencyLedger` (lauren-ai)
  replays a tool result across a transport-retry rollback instead of re-executing
  it, so side-effecting tools (`write_file`, `run_bash`, `git_commit`) apply once.
  Replay is rollback-scoped (a `promote`/`committed`/`pending` model), so a
  legitimate repeat call within one attempt still runs live; replayed results are
  rekeyed to the current `tool_use_id`.
- **Fixed** a provider 400 (`tool_result ... must have a corresponding tool_use
  block`) introduced by the first-cut ledger: it deduped a repeat `(name,input)`
  call within a single attempt and replayed a stale `tool_use_id`.
- **Phase 2 — durable journal.** `ShortTermMemory` is now a projection of an
  append-only, `fsync`-ed `ConversationJournal`; every transition is durable, so a
  crash mid-turn no longer loses the in-flight turn, and `--resume` folds the
  journal back into memory. Removed the superseded SQLite `conversation_store.py`.
- **Phase 3 — resumable execution.** Turn-lifecycle markers + a
  `DurableIdempotencyLedger` + a `RunCoordinator` detect a turn interrupted by a
  hard crash and re-drive it from where it left off, replaying already-completed
  tools. Defers to the PRD-94 workflow resume when a workflow run is in progress.

### Removed — Kernel runtime trio (PRD-128)

- Deleted the unwired `agenthicc.runtime` package — `CommunicationTools`, `AgentPool`,
  `AgentRecord`, and `Scheduler` (`runtime/comm_tools.py`, `runtime/pool.py`,
  `runtime/scheduler.py`). This was the original PRD-01/PRD-03 kernel agent-execution
  layer, superseded by lauren-ai's `AgentRunnerBase` and the `agenthicc.workflows`
  runners. It had zero production consumers: nothing live emitted the events it
  produced, every live `EventProcessor` uses `NoOpEffectExecutor` (so its effects were
  discarded), and `AppState.agents` / `AppState.tasks` were read by no live code. Only
  its own unit/integration tests instantiated it.
- Removed the five tests that exercised the trio: `test_agent_pool.py`,
  `test_comm_tools.py`, `test_scheduler.py`, `test_mcp_connect.py`, and
  `test_runtime_cycle.py`.
- Documentation sync: removed all references to the trio (and to the already-removed
  PRD-116 `agenthicc.workflow` package that lingered alongside it) from CLAUDE.md,
  AGENTS.md, CONTRIBUTING.md, README.md, `llms.txt`, `llms-full.txt`, the `docs/`
  site (deleted `reference/communication-tools.md` and `guides/agents.md`), and the
  shipped reference skills (deleted `skills/writing-agents`; cleaned
  `skills/testing-agenthicc` and `skills/extending-with-hooks`).
- **Deferred to a follow-up (Phase 2):** pruning the now-orphaned kernel reducer
  branches (`_agent_spawn_request`, `_task_created`, `_task_assigned`,
  `_workflow_node_added/removed`, `_agent_status_changed`), the
  `EffectType.spawn_agent` / `assign_task` / `start_workflow_node` members, the
  `AppState.agents` / `AppState.tasks` fields + `AgentInstance` / `Task` dataclasses,
  and the now-inert `agent_pool_size` / `max_parallel_tasks` config fields.

---

## [0.1.0] — 2025-01-01

### Added — Kernel

- `AppState` immutable dataclass — single source of truth for all runtime state
- `EventProcessor` — multi-producer single-consumer asyncio queue; applies pure reducers
  sequentially; append-only JSON-lines event log; periodic snapshot; subscriber notification
- `root_reducer` — pure `(AppState, Event) → (AppState, list[Effect])` with handlers for
  12 event types: `IntentCreated`, `IntentStatusChanged`, `AgentSpawnRequest`,
  `AgentStatusChanged`, `WorkflowCreated`, `WorkflowNodeAdded`, `WorkflowNodeRemoved`,
  `WorkflowNodeStatusChanged`, `TaskCreated`, `TaskAssigned`, `ToolRegistered`,
  `HookRegistered`
- `restore_from_log()` — replays the JSON-lines event log for crash recovery;
  tolerates corrupt trailing lines from mid-write crashes
- Copy-on-write `AppState.with_*()` helpers for zero-mutation state updates
- `Effect` / `EffectType` descriptors for side-effectful actions

### Added — Workflow Engine

- `find_ready_nodes()` — O(n) scan returning all dispatchable pending nodes
- `detect_cycle()` — 3-colour iterative DFS cycle check; used before every node addition
- `topological_sort()` — Kahn's algorithm; raises `CycleError` on cycles
- `DAGExecutor` — concurrent node dispatch via `asyncio.Semaphore`, double-dispatch
  prevention, auto-skip of nodes whose dependencies failed, `run_workflow()` drives
  to terminal state via subscriber-based event loop
- `IntentParser` — regex/heuristic goal extraction (polite-prefix stripping, entity
  extraction, deadline/priority constraint detection)
- `IntentValidator` — capacity check against `max_concurrent_intents`
- `StaticPlanner` — JSON task-array → `NodeSpec` list with single-node fallback
- `LlmPlanner` — runner-injected planner with JSON parse + fallback
- `WorkflowModifier` — atomic node add/remove with DAG integrity guarantees

### Added — Agent Runtime

- `AgentPool` — `asyncio.Queue`-based idle/busy pool with `acquire()` / `release()`
- `Scheduler` — assigns oldest pending task to idle agent via kernel events
- `CommunicationTools` — 9 async methods covering all PRD inter-agent communication:
  `agent_spawn`, `agent_send_message`, `task_create`, `task_assign`,
  `workflow_modify` (with inline cycle guard), `application_log`, `application_ui_update`,
  `tool_define`, `hook_register` — every method emits kernel events, never mutates state

### Added — Tool Execution Layer

- `Tool` ABC with `execute(args, ctx) → Any`
- `ToolResultEnvelope` dataclass — unified ok/error result with duration_ms
- `LifecycleHook` ABC — `on_before → Rejection`, `on_after`, `on_error → RecoveryAction`
- `RecoveryAction` enum: `RETRY`, `FALLBACK`, `ESCALATE`, `SKIP`
- `HookRegistry` and `HookRunner` — parallel hook gather via `asyncio.gather`
- `LaurenToolHookAdapter` — bridges agenthicc hooks into lauren-ai `ToolHook` protocol
- `load_hook_from_dotpath()` — importlib-based dynamic hook loading
- `AgenthiccToolExecutor` — permission → before-hooks → `asyncio.wait_for` execution →
  after-hooks → error-hooks (RETRY honored once) → ToolCallStarted/Complete events
- `execute_parallel()` — fan-out up to `tool_call_budget`, extras get budget_exceeded
- `WorkspaceView` — `os.path.realpath`-based path-prefix sandbox; blocks traversal,
  symlink escape, and absolute escapes
- `NetworkGuard` — domain allow-list with subdomain matching

### Added — Memory Architecture

- `SessionMemoryLayer` — in-process LRU+TTL cache (CPython-safe lock-free reads,
  serialised writes via `asyncio.Lock`)
- `ProjectMemoryLayer` — SQLite key-value store (namespaced) + content-addressed artifact
  table (sha256 hex artifact IDs)
- `GlobalMemoryLayer` — user-wide SQLite at `~/.agenthicc/global.db`
- `MemoryRouter` — tier routing with permission checker; `read`, `write`,
  `publish_artifact`, `read_artifact`
- `SemanticIndex` — cosine-similarity bag-of-words vector search (zero extra deps)

### Added — TUI

- `TranscriptModel` — pure Python rendering model: labeled agent turn blocks,
  tool call entries with `ToolCallState` (pending → running → success/failure),
  Braille spinner frames, cost/token footer
- `diff_lines()` — `difflib.SequenceMatcher`-based line diff (keep/add/remove)
- `TUIEventAdapter` — maps kernel events to `TranscriptModel` mutations;
  `subscribe_to()` + `sync()` for incremental replay; `consume(queue)` for live feed
- `render_frame_ansi()` — positions input bar unconditionally on the last terminal row
  (`rows`); menu overlay anchored above status line; never displaces input bar
- `build_app()` — prompt_toolkit `Application` with `HSplit` layout; slash-command
  detection; `ConditionalContainer` menu overlay; headless JSON-lines fallback
- `INPUT_PROMPT = "> "` — consistent input prefix across TUI and headless

### Added — Configuration & Security

- `load_config()` — deep-merge TOML from `agenthicc.toml` + `~/.agenthicc.toml`;
  user config overrides project config; graceful missing-file handling
- `AgenthiccConfig` — typed dataclass hierarchy: `ExecutionSettings`, `MemorySettings`,
  `SecuritySettings`, `ApiSettings`, `ToolSettings`
- `PermissionChecker` — fnmatch pattern matching against `SecurityPolicy.permission_rules`;
  fail-closed default; path-prefix and network-domain condition matching

### Added — Headless API

- `create_app()` — FastAPI application with lifespan-managed `EventProcessor`
- `POST /v1/intents` — submit intent text; returns `intent_id`
- `GET /v1/intents/{intent_id}` — poll status; 404 on unknown
- `GET /v1/state/summary` — agent/workflow/intent counts + last event type
- `WebSocket /v1/ws` — streams state summary JSON on every kernel event
- API key authentication via `Authorization: Bearer` header

### Added — lauren-ai Integration

- Signal bridge pattern: `SignalBus` handlers convert `lauren_ai` lifecycle signals
  (`ModelCallStarted`, `ToolCallStarted`, `ToolCallComplete`, `AgentRunComplete`)
  into agenthicc kernel events
- `_build_runner_for_agent()` from `lauren_ai.testing` used to resolve tools and
  connect runners in tests
- Three E2E tests using real `AgentRunnerBase` + `MockTransport` against the kernel

### Added — Tests

- 276 tests across 26 files (15 unit, 7 integration, 4 e2e)
- Hypothesis property-based testing for reducer purity and determinism
- pyte vt100 emulator TUI tests verifying input bar position on last row
- FastAPI `TestClient` + WebSocket integration tests
- Full Argon2 refactor E2E scenario: 3 parallel agents, test failure, debugger recovery

---

[Unreleased]: https://github.com/agenthicc/agenthicc/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/agenthicc/agenthicc/releases/tag/v0.1.0
