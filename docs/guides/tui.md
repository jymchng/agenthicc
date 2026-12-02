# Terminal workspace

The current interactive UI is a Rich Live workspace. It is not the older
prompt-toolkit `build_app()`/`TranscriptModel` design referenced by historical
docs.

At start-up the session prints a three-line header, runs a pre-flight check, and
may ask whether to work in a new directory; see
[the start-up header](#the-start-up-header).

The scroll buffer reads as a conversation, not a log (TUX-06):

- **Your message.** It is a `user_bg` band with the `accent` `❯` and a hanging
  indent. A message longer than 12 lines shows its first four lines and
  `[+N more lines]`; the event keeps the whole text.
- **Mentions.** They show as chips directly under the message
  (`@src/app.py  @docs/`). A mention that cannot be resolved (missing, outside
  the workspace, too large) is a `warning` chip with its reason,
  `! @docs/missing.md not found`. It is never a failed tool row, and the model
  still receives the unresolved-mention note.
- **Turn headers.** An assistant turn has no header while the agent is the
  default and the model has not changed; its text simply follows your message.
  A header such as `◆ reviewer · sonnet-4.6 · 14:02` marks a change of agent
  or model, or a return after more than 30 minutes. Times are local `HH:MM`;
  the time zone is shown only by `/status` and the transcript details.
- **Rhythm.** One blank row comes before each new block. Consecutive tool rows
  have none between them.

A compaction is shown as one live row and one result row (see
[Compaction](#compaction)).

## Runtime components

| Component | Location | Responsibility |
|---|---|---|
| Reactive state | `tui/conversation_store.py` | Conversation, input, metrics, mode, overlays, approvals, workflow progress |
| Workspace root | `tui/workspace/workspace.py` | Owns one live block for the application lifetime |
| Live region | `tui/workspace/live_region.py` | Writes the live block by line diff; repaints around scroll-buffer output |
| Frame scheduler | `tui/workspace/frames.py` | Merges redraw requests into capped frames; frame statistics |
| Scroll buffer | `tui/workspace/appender.py` | Prints conversation and tool events above the live block |
| Live components | `tui/workspace/components.py` | Status line, composer and its frame |
| Status-line inputs | `tui/statusline.py` | Git branch, the user status-line command, `/status` |
| Overlay host | `tui/workspace/overlay.py` | Shows one active overlay and redraws the workspace |
| Input session | `tui/input/unified_session.py` | One raw-mode lifetime and capability pipeline |
| Terminal backend | `tui/terminal/` | POSIX/Windows raw mode and key reads |
| Trigger system | `tui/trigger.py`, `tui/triggers/` | Slash commands and `@` mentions |

## Screen model

```text
terminal
├── scroll buffer
│   ├── idle/session headers
│   ├── agent text
│   ├── tool results and collapsed tool groups
│   └── workflow/system/retry notifications
└── permanent live block
    ├── overflow bridge (while a tool group is collapsed)
    ├── composer frame: title, prompt, mode badge (or an overlay in its place)
    ├── subagent panel (while a pool has rows)
    ├── status line
    └── one notice or one contextual hint row, or nothing
```

Idle, the live block is four rows (TUX-02). The composer sits between two
rules, as in Claude Code: the session title and the mode badge sit at the end
of the top rule, and one status line follows.

```text
────────────────────────────────────── fix flaky scheduler test · Safe ─
❯ ask, or type / for commands, @ for files
────────────────────────────────────────────────────────────────────────
 ● Idle · ◆ 2 sessions need you ← · ctx 12% ▰▱▱▱▱ · opus-4.8      /help
```

- **The chevron and rules** use the yellow `frame` theme token, agenthicc's
  brand colour (a darker yellow in the light theme).
- **The cursor** is Claude Code's block cursor: the character under it is
  drawn in reverse video, and a reversed space marks the end of a line. On an
  empty prompt it sits on the first letter of the dimmed placeholder.
- **The state segment** says what the agent is doing (TUX-10), in words, never
  as an internal tool name. While it works it turns agenthicc's flower
  (`✿ ❀ ❁ ❃ …`); while the model is thinking or writing, a bold letter
  sweeps back and forth across `Thinking` or `Writing`. The word comes from
  the tool's family:

  | The agent is… | The line reads |
  |---|---|
  | thinking, before the first text or while the model is reasoning | `Thinking` |
  | writing the answer: its text arrived in the last 2 s ([UXR-03](#the-answer-as-it-is-written)) | `Writing` |
  | reading or listing | `Reading src/app.py`, `Listing src/` |
  | searching | `Searching "TODO" in docs/` |
  | running a command | `Running npm test` |
  | editing or writing | `Editing src/app.py`, `Writing notes.md` |
  | a plugin or MCP tool | `Using <its operation word>` |
  | subagents are working | `Working with 2 agents` |
  | a provider call failed and is being retried | `Retrying` (the [live retry line](#retries) says the rest) |
  | a dialog waits for you | `◆ Waiting for you · approve a command` |

  The elapsed time follows in `muted` after 3 s (`Running npm test · 12s`), and
  the tokens the provider has streamed for this request (`↓ 2.1k tokens`) after
  10 s, when it reports usage. A long target is shortened in the middle before
  the state is cut. While a dialog waits, the flower stops and the line uses
  the `warning` token. `reduced_motion` shows a still `●` and the same words,
  so two frames half a second apart are identical, and a screen reader hears
  one plain sentence (`Reading src/app.py, 12s`). Compaction has its own row
  below the transcript (see [Compaction](#compaction)); the status line does
  not repeat it.
- **Running calls.** Tool calls that are still running, and background
  terminals, show between the transcript and the composer. Each has a
  blinking `●` and, in parentheses after it, how long it has run; the dot blinks half a second on and
  half a second off, and holds still under `reduced_motion` or the screen
  reader. When a call completes, its row leaves the live region and its
  permanent row is printed to the transcript.

  ```text
  ● $ uv run pytest tests/unit -q (8m 10s)
  ● $ npm run dev (background · 3m 2s)
  ```

- **The title** is the session's first prompt (its first line, cut to 80
  characters as a background session's intent is), or `new session` before
  there is one. A resumed transcript restores it.
- **The mode badge** is the permission mode in its `mode_*` theme token,
  after the primary agent when another than `default` is chosen.
  `[ui] composer_frame = "box"` draws the prompt in a rounded box instead
  of between rules.
- **The status line** shows segments in a fixed priority order and drops the
  lowest ones when the line is too narrow; a segment is never cut mid-word:

  | Priority | Segment | Shown when |
  |---|---|---|
  | 1 | `● Idle`, a spinner with `Thinking` / `Writing` / `Running <tool>` and the elapsed time, or `◆ Waiting for you` | always |
  | 2 | `◆ N sessions need you ←` (AGX-10) | a background session needs you |
  | 3 | `ctx 42% ▰▰▱▱▱`, green below 60 %, amber below 85 %, red above | after the first response that reported usage |
  | 4 | the model, short (`opus-4.8`; the provider when it is not the default) | always |
  | 2 | the running workflow and its phase, from the workflow's own run handle for every runner (built-in or plugin): `◆ goal_flow → Decide goals phase 2 of 5, attempt 2 of 5` (`attempt N of M` counts the tries at this phase and shows from the second; shortened to the phase, then the workflow, never dropped first; `paused` while the person has paused the run, `stopped` after a failure, a phase that gave up, or Ctrl+C; nothing once complete) | a workflow is running, paused or stopped |
  | 5 | subagent workers `1/3 workers`, workflow breadcrumb, pending authored sets, running background sessions, startup work still loading | when active |
  | 6 | tokens `↑12k ↓3k` (`≈` when partial) and cost `$0.42` (`~` when estimated) | only when the provider reported them |
  | 7 | the git branch, `*` when the tree has changes | in a repository |
  | right | the shortcuts hint (`/help`) | 60 columns and more |

  The context meter divides the input tokens the provider reported for the
  latest main-agent call (cache reads and writes included) by the model's
  context window (`ExecutionSettings.effective_context_window()`). Below 60
  columns the frame becomes two rules and the status line keeps only the
  state, attention and context segments; below 40 columns only the state.

  The workflow breadcrumb follows the current frame and phase. Use
  `/workflow stack` for run IDs and origins. Entered, returned, and abandoned
  frames appear in the transcript. A publication notice lists the loaded
  artifacts, short digests, declared capabilities, and undo commands.

  With the `stage_only` policy, the footer counts sets awaiting approval.
  Use `/authored list` to review those sets and `/catalog` to see the agent's
  current catalog.
- **The hint row** appears only for contextual keys: while a turn runs
  (`Esc stop` for a plain turn, `Esc pause run · Ctrl+C stop run` in a workflow
  run; see [Esc and Ctrl+C](#esc-and-ctrlc), plus the subagent keys while a
  pool is shown),
  with a condensed paste, or during a background-terminal wait. Idle, there is
  none: the always-available keys are in `/help`. A notification, the `/loop`
  status or an attention toast takes the hint row's place, wrapped whole.
- **The reasoning effort** is shown after the model when one is in force, for
  example `opus-4.8 · high`. It is hidden when no effort is set and when it is
  `none`, appears in the warning tone for `xhigh` and `max`, changes as soon as
  `/effort` changes it (also while a turn runs: the running turn sends the new
  effort with its next provider request), and is dropped before the model on a
  narrow terminal.
  The welcome banner and the screen-reader status show it the same way.
- **Absent values are not shown.** "cost unknown" and "usage unavailable" never
  appear on the status line, and the session ID and working directory are not
  in the live block: `/status` prints them, together with the model, provider,
  mode, turns, tokens, cost (or why there is none), context use and the paths
  of the session log and memory journal.
- **Overlays.** The agents hub owns the bottom rows: while it is open the
  composer frame and its hint row are hidden, so the hub's hint row is the only
  one. Closing it restores the composer exactly (draft, cursor and paste). Any
  other overlay is drawn between the frame's two rules.

### A user status line

`[ui.statusline] command` replaces segments 3–7 with the first line a command
prints:

```toml
[ui.statusline]
command = "~/.agenthicc/statusline.sh"
```

The command runs in the working directory with the same scrubbed environment
and resource limits as the agent's `[tools.exec]` children, at most once a
second and only after the state changed, with a 500 ms timeout. It reads a JSON
object on stdin with `session_id`, `title`, `cwd`, `git_branch`, `model`,
`provider`, `mode`, `state`, `context_used_pct`, `tokens_in`, `tokens_out`,
`cost_usd`, `agents_need_you` and `workers_running`; a value that is not known
is `null`. Every control sequence except SGR colour is removed from its output,
which is fitted to the space left. A command that fails or is too slow brings
the built-in segments back and is named once in a notice. A project's
`.agenthicc/agenthicc.toml` may set the command only once the file is trusted
(`agenthicc trust add .agenthicc/agenthicc.toml`); an untrusted project's
command is ignored.

`Workspace.start()` is called once, before the processor and input loop begin;
`Workspace.stop()` is called once during teardown. Starting/stopping the block
per turn causes cursor races and duplicated status lines.

Terminal resize signals are debounced into one repaint after the new geometry
settles. That frame erases the block at its old height and paints every row
again, in one write, so an active plan review remains a single overlay instead
of leaking duplicate frames into scrollback.

### The start-up header

Right after the first frame the session prints its header into the scroll
buffer: at most three rows, one more notice row when a check fails (TUX-03).

```text
 ◆ agenthicc 0.42.0                                   what's new: /release-notes
   opus-4.8 · anthropic · Safe mode
   ~/py…/agenthicc  (main)
```

- **Line 1** is the name in `accent` and the installed version, read from
  package metadata. `what's new: /release-notes` is right-aligned on it, and
  appears only on the first start after the version changed.
- **Line 2** is the model, the provider and the mode.
- **Line 3** is the working directory, with the home directory written `~`
  and the middle of a long path cut (`~/py…/agenthicc`), and the git branch.
- **Under 60 columns** lines 2 and 3 merge into one paragraph of at most two
  rows.
- **The first run on a machine** also shows the mascot and the tagline beside
  the lines (four rows), and never again. `[ui] banner = "full"` always shows
  them; `banner = "off"` prints nothing before the composer, except a failed
  pre-flight notice. The default is `"compact"`.

What agenthicc remembers is in `~/.agenthicc/state.json`: the version that last
started (so the first run and an upgrade are known), the last version whose
notes `/release-notes` showed, and a counter that rotates the composer's tip. It
is not configuration; delete it to see the first run again.

#### The pre-flight check

`agenthicc.runners.preflight.check_session(config, env)` answers whether a turn
can succeed, from the configuration and the environment alone: no request is
sent and no process is started. The header, `/status` (a `Pre-flight` row) and
`agenthicc config show` print the same findings.

| Check | Fails when | Blocks prompts |
|---|---|---|
| Credentials | The active provider or saved profile has no resolvable key: its `api_key` or `SecretReference`, its `api_key_env`, the `[execution]` equivalents, or the provider's variable (`ANTHROPIC_API_KEY`; `ANTHROPIC_AUTH_TOKEN` also counts). Ollama needs none | Yes |
| Model | No model is configured and the provider has no default in `PROVIDER_DEFAULT_MODELS` | No |
| Workspace | The working directory is not writable and the mode is not Plan | No |
| Tools | `bwrap` is missing on Linux in a project with `.agenthicc/environment.toml`, or `rg` is missing (an info notice: search falls back to the built-in scanner) | No |

The `/model` picker asks the same question of each choice
(`runners.preflight.credential_state`, which `provider status`, the model catalog and
detached launches also ask), so it offers a provider exactly when a turn on it would pass
this check, and says what to set or run when it would not.

A failed check prints one notice under the header, naming the fix:

```text
 ! No API key for anthropic. Set ANTHROPIC_API_KEY, or run /model to pick another provider.
```

The composer stays usable for slash commands. Submitting a prompt while the
credential check has failed sends nothing to the provider: the notice appears
again, the prompt stays in the composer, and `/model` runs. The check runs again
at each submission, so exporting a key in another way, or switching provider
with `/model`, unblocks it. When every check passes nothing is printed.

#### Work in this directory?

A directory that is not a git repository, has no `.agenthicc/agenthicc.toml`
and has no earlier session, or the home directory, asks once, in a dialog:

```text
╭─ Work in ~/Downloads? ──────────────────────────────── Safe ─╮
│  agenthicc can read and change files here.                    │
│  ▌ 1  Yes                                                     │
│    2  Yes, in Plan mode                                       │
│    3  Choose another directory…                               │
╰─ ↑↓ choose · Enter confirm · Esc not now ─────────────────────╯
```

A directory holding an `AGENTS.md` or `CLAUDE.md` asks too, whatever it is, and
the dialog says so ("AGENTS.md will be sent to the model with every request."):
the answer is what lets the project's instruction files reach the model (see
[project instructions](configuration.md#project-instructions)).

The answer is stored per directory in `~/.agenthicc/trust.json`, beside the
extension trust records (`ExtensionTrust.workspace_decision`). "Yes, in Plan
mode" also starts every later session there in Plan mode. "Choose another
directory…" asks for a path and restarts the session in it. Esc is "not now":
nothing is remembered and the question returns next time.

#### Composer suggestions

The empty composer's dimmed placeholder follows the context, most specific
first: `try /init to write AGENTS.md for this repository` when the repository
has no `AGENTS.md`; `resume your last session: /resume` when the newest other
session of the directory stopped in the middle of a turn; `2 sessions need you ·
press ←` while background sessions wait; otherwise one of twenty tips such as
`Ctrl+R searches history` or `/compact summarises the conversation to free up
context`. The tip advances once per session and never changes while it is
visible. A tip that names a key shows the key your key bindings give that action.

Tab on the empty prompt accepts a suggestion that is a command: it puts
`/init`, `/resume` or the tip's command in the prompt without sending it. With
no such suggestion, or a draft, Tab still switches to the next agent.

#### Release notes

`/release-notes` opens a pager (a scrollable dialog) with the entries of the
packaged `CHANGELOG.md`: the installed version, every version since the last one
whose notes it showed, and `Unreleased`, the work in this build that no release
has. `↑↓` scroll, `PgUp`/`PgDn` page, `Esc` or `q` close. `/resume` opens the
agents hub on its History tab, where Enter resumes a saved session.

### Rendering

Redraws cost what changed, not what is on screen (AGX-11):

- **Frames.** Signals request a frame instead of drawing. The scheduler draws
  at most one frame per `[behaviour] frame_interval_ms` (16 ms), merging every
  request made meanwhile. Typing, cursor moves and overlay keys draw on the next
  event-loop iteration. The spinner advances at 10 Hz, and only while a turn or
  compaction is running; an idle TUI draws no frames.
- **Rows.** Each frame is a list of rows rendered at exactly the terminal width,
  so the terminal never wraps one. Status-line and frame rows are built as
  markup and rendered once per distinct row, width and theme, so an unchanged
  row parses no markup. The status line's segments 2–7 are rebuilt only when a
  signal they read changes; a spinner frame recomputes the state segment alone.
- **Composer.** Each logical line of the prompt is folded at the width and the
  fold is cached per line, so a keystroke in a 200-line prompt re-folds one line.
  At most `[behaviour] composer_max_rows` rows (12) are shown around the cursor;
  `↑ N more lines` / `↓ N more lines` stand for the rest.
- **Writes.** The live region keeps the rows it last wrote and rewrites only the
  rows that differ. Within a changed row, segments shared with the old row at
  its start and end are not written again, so a spinner frame overwrites the
  one spinner cell, well under 80 bytes. A resize, a
  width change or a frame that changes more than half of the rows is a full
  redraw. Output printed while the block is live (the scroll buffer, or anything
  written to stdout/stderr) is printed above it and the block repainted below.
- **Synchronized output.** On POSIX terminals the first raw-mode entry asks
  (DECRQM) whether mode 2026 is supported; the key reader consumes the answer.
  If it is, every write is bracketed with `CSI ? 2026 h` … `CSI ? 2026 l` so the
  terminal presents it at once. Windows is not asked, because its console input
  would deliver the answer as typed characters.

`/perf` prints how many frames the session drew, render and write time
percentiles, characters per frame and whether synchronized output is on. It
also prints event-loop lag. Keys, frames and every subagent share one asyncio
loop, so lag is a direct measure of how unresponsive the TUI is. A sampler
wakes every 50 ms and reports p50, p95 and the maximum lateness. When the loop
has not ticked for 250 ms, a watchdog thread records the loop thread's stack,
and `/perf` lists the last five stalls with their duration and the code that
was running (`stall 401 ms at path/to/tool.py:19 in read_everything`). A
garbage collection holds the GIL and stalls the loop from whichever thread
triggered it, while the loop thread looks idle, so collections are timed too:
a stall that was mostly collection reads `garbage collection (450 ms)`.
The stall monitor is covered by `tests/unit/test_loop_lag.py` (it records the function that
caused a stall and attributes a collection). There is no wall-clock lag gate in the test
suite: a lag budget cannot pass on a saturated host, so the owner removed those gates
(`test_subagent_loop_lag`, `test_reload_lag`, the idle-loop test) on 2026-12-01.

The shared animation frame advances only while an animated status is active:
thinking, tool execution, recovery, or compaction. Idle, complete, and error
states do not publish frame ticks, and the workspace defensively ignores
compatibility frame writes in those static states. This prevents captured
terminals that do not interpret Rich's erase controls from accumulating
identical `● Idle` status lines while preserving active animation and ordinary state
redraws.

Tool calls are one row each; see [Tool rows](#tool-rows). When a tool group
is collapsed (more than `[tools] max_live_tool_calls` successful calls in a
row), its `└ …and N more tool calls` row is flushed to the scroll buffer at the
next conversation boundary and immediately when the agent is interrupted; it is
never left only in the live status footer. A failed call always prints.
Subagent pool headings, worker-completion rows, and pool summaries are level-1
scrollback rows alongside tool headings; only the worker previews below a pool
heading are indented as child rows. A pool that does not fully succeed is
labeled `Subagents Failed` and ends with one blank row before the next scrollback
block.

### The answer as it is written

The model's text shows while it writes it, not when it has finished (UXR-03):

- **Finished blocks go to the scrollback.** Everything up to the last blank line
  outside a code fence is printed once, with the same renderer as the final
  answer. A fenced code block, a `|` table and a list item are never cut in the
  middle; a block of more than 40 rows prints its first 32 (the rest continues
  as the same code block or table).
- **The block in progress shows above the composer** as at most 8 plain rows;
  `…` stands for earlier rows of the same block. It is replaced as it grows and
  leaves when the message ends. At most 20 updates a second are drawn.
- **The state says `Writing`** while text arrived in the last 2 s, and `Thinking`
  before the first text and while the model reasons.
- **The message ending prints the rest.** Each paragraph appears exactly once;
  a transcript that is replayed or paged into `/history` has no streaming state
  and prints the whole event, as before.
- **A stopped answer keeps its text.** On `Esc` or `Ctrl+C` the finished blocks
  stay and the block in progress is printed with a dim `(interrupted)`. When the
  provider fails mid-answer the same happens with `(incomplete)`, and the error
  notice follows. The log gets one `text` event with `"interrupted": true`
  (and `"incomplete": true` for a failure) before the closing row, so the
  replay, a resume and `/history` show the same text. A try that is retried
  keeps its text the same way, and the retry's text follows it from its start.
- **A screen reader** gets whole paragraphs only, each printed once, and no
  block in progress; `reduced_motion` draws the block in progress but turns no
  flower.

```toml
[ui]
stream_text = true   # false: print the answer once, when the model has ended its message
```

`stream_text = false` is for a terminal that cannot afford the redraws. It
applies to the whole session and gives the agent turn nothing to stream to, so
an interrupted answer then leaves no text, as before this setting existed.

### Retries

A provider request that fails is retried by two loops: lauren-ai retries the
provider step, and agenthicc's transport loop retries around it with a backoff.
Every retry of either loop is recorded as an event, and the run of them from
the first failure to its outcome is one **retry episode**. An episode is one
line while it lasts and one row after, however many retries it took.

While the episode runs, one row sits under the transcript, above the composer,
and updates in place. The transcript does not grow:

```text
⟳ Server error from anthropic (HTTP 500) · attempt 3 of 10 · next try in 4s · gives up in 8m · Esc stops
⟳ Cannot connect to 127.0.0.1:9 (connection refused) · attempt 5 of 10 · next try in 14s · gives up in 8m · Esc stops
⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 (4 retries) · next try in 16s · gives up in 6m · Esc stops
◜ Rate limited by openai (HTTP 429) · attempt 7 of 10 · trying now · gives up in 6m · Esc stops
```

- The wait counts down once a second. While the request is out, a ring turns
  in place of the `⟳` mark and the row says `trying now`, until the provider's
  reply begins to arrive. Both use the clock the live block already has; there
  is no new timer.
- `attempt 7 of 10` is the try that failed and the transport loop's limit
  (`[execution] transport_max_retries`; the first try is attempt 1). The
  provider-step retries inside that try are counted with it, `(4 quick
  retries)`; `quick` is dropped when the wait is longer than 10 s.
- The line says how long the retries go on. With the default
  `[execution] transport_retry_max_total_s = 600` it reads `gives up in 8m`,
  counted from the episode's first failure (a ten-minute ceiling), and with
  `0` it reads `no time limit`. The time spent working before the first failure
  never counts, and a turn that recovers and fails again starts a new episode.
- `Esc stops` names the key that ends the retries. In a workflow run Esc pauses
  the run instead, and the line says so (`Esc pause run`), as the hint row does.
  A `/model` typed during the wait is queued behind the turn and does not
  change the next try: press Esc, then `/model`.
- The heading is the failure's kind, provider-step retries included:
  `Rate limited by …` (HTTP 429), `Server error from …` (HTTP 500 and the other
  5xx) or `… is overloaded` (503, 529), `… did not answer in time` (a timeout),
  `Cannot connect to host:port (connection refused | host not found | TLS
  handshake failed | network unreachable)` and `Lost connection to host:port
  (connection reset | connection closed)` (a network failure), `Request
  rejected by …` (a request the provider refused) and `Request to … failed`
  only for a failure agenthicc could not classify. The host is the request's
  `host[:port]` (or the configured base URL's), never its user information,
  path or query. A 429's `retry-after` header sets the wait when it is longer
  than the backoff, and the wait is then exactly the provider's number.
- A narrow terminal drops fields in this order: the key, the provider's name,
  the HTTP status (and the network reason), the quick retries, the time limit,
  the attempt. The wait stays.
- With `reduced_motion` or `screen_reader` there is no ring, no countdown and
  no quick-retry count: the row ends in the time the attempt's request was
  scheduled for (`next try at 10:21:13 AM`), so it changes only when the
  attempt does, and nothing is written to the terminal in between. The time
  limit is the time of day too (`gives up at 10:31:00 AM`). Before the first
  transport retry it reads `retrying`. A screen reader hears each attempt once
  (`Rate limited by openai. Attempt 7 of 10. Gives up at 10:31:00 AM.`).
- The status line's state segment reads `Retrying` for as long as the row shows.
- With the ASCII glyph set the mark is `~`.

When the episode ends without failing the turn it leaves one row:

```text
 ⟳ Rate limited by openai · recovered after 3 retries (2m 41s)
 ⟳ Rate limited by openai · stopped by you after 4 retries
```

| The episode… | The row says | Then |
|---|---|---|
| recovered: the provider answered | `recovered after N retries (time)` | the reply |
| gave up: the turn failed | no row | the [failure block](#turn-failures), the one failure notice, which states `gave up after N attempts over time (R requests)` |
| was stopped: Esc or Ctrl+C | `stopped by you after N retries` | `✾ Interrupted after …` |
| has no outcome in the log (the session ended) | `ended after N retries` | |

`R requests` is the first request and one more for every retry of either loop,
counted from the events. One retry that worked in under five seconds leaves no
row. The time of a recovery runs from the first failure to the retry that
worked. One failure is one notice: an episode that gave up leaves no row of its
own, so the count is never printed twice.

The per-attempt detail is one step away. `/details verbose` prints each attempt
under the row, and in the [transcript view](#the-transcript-view) the episode
is one item that Enter expands:

```text
 ⟳ Rate limited by openai · stopped by you after 2 retries
  └ 5:04:43 AM  attempt 1 of 5 · HTTP 429 · wait 38s · 2 quick retries · Rate limit reached
  └ 5:05:23 AM  attempt 2 of 5 · HTTP 429 · wait 38s · 2 quick retries · Rate limit reached
  └ last try · 4 quick retries
  └ provider said: You've exceeded your current quota, please check your plan.
```

The provider's own message is shown whole on that last line, cut with an
ellipsis when the row is narrow, or not at all: a one-word fragment is never
shown. Full chained exception details remain at debug log level.

The same folding applies wherever a transcript is drawn: a resumed session's
replay, the transcript view, the fullscreen pane (which leaves a running
episode to the live row), and the agents hub. The hub's detail transcript
shows the row, its peek panel adds a `retry` line while the episode is the
newest thing in the transcript, and its Activity column shows where a running
session's episode stands (`Rate limited by openai (HTTP 429) · attempt 2 of
5`). A subagent worker's retries show on its own panel row
(`Rate limited (HTTP 429) · attempt 1 of 2`) and never in the parent's
transcript.

Two things follow from folding at draw time. A recovered episode's row is
printed in the scroll buffer when the provider's reply begins; the transcript
view and the fullscreen pane read the log, where the reply's first event is
written when the reply is whole, so the row appears there a little later. And
a resumed session whose log ends in the middle of an episode shows `ended
after N retries` when the next message is sent; a session that closes while
one is running prints where it stood (`attempt k of n`).

The events keep their shape; a retry event now also records why the request
failed, in optional fields (`cause`, `host`, `network`, and `status_code` on the
provider-step `system` event), which a log written by an older release lacks and
a reader that does not know them ignores. `network_retry`,
`provider_recovery_retry` and the provider-step `system` text are written to the
session log one per retry, and
the kernel still receives `TransportRetryScheduled` and
`ProviderRecoveryRetryScheduled`. Folding happens when a transcript is drawn, so
a log written by an older release folds the same way; such a log does not name
the provider of an episode that recovered, because only a failed turn's `error`
event stores it. Headless and background output emit the events as before.

### Compaction

While the conversation is compacted, a row sits under the transcript, above the
composer, in the quiet accent of the theme:

```text
◜ Refreshing context · 2s
```

The ring turns once a second on the frame clock and the time moves every
second. `reduced_motion` and `screen_reader` hold the ring still as `◌` (and
`o` with ASCII glyphs) and the time still advances; a screen reader is told
"Refreshing context." once. The row is the only indicator: the status line does
not repeat it. It is there from `0s`, so the layout does not shift as time
passes.

A thin bar appears under the row only when the compaction can measure how far
it has got:

```text
◜ Refreshing context · 2s
━━━━━━━━━━━━━━━━━━━━╸─────────
```

Most compactions are one model call and have nothing to measure: they show the
spinner alone. A history too long for one call is summarised in several (a
call per chunk, then a merge), and the bar then follows the calls that have
really finished, in half-cell steps; it moves only when a call finishes, has no
percentage, and never moves back if another round turns out to be needed. It is
the accent colour on a muted track, 30 cells wide or less, and is left out on
a terminal too narrow to draw it.

When the compaction ends, the row leaves and the transcript gains one notice,
drawn from the `compaction_status` event (its `elapsed_s` is the time taken):

```text
 ✓ Context refreshed · 849 tokens · 3s

 ✗ Context refresh failed · 3s
   Compaction blocked: no protocol-safe history boundary can fit
```

A summary that fell back to keeping recent exchanges is still a success and
says so underneath. With `screen_reader` the markers are `Done:` and `Error:`.

### Tool rows

Each tool call is one row: the operation, a human summary of its target, and
quiet detail (TUX-06). Success is quiet: there is no `Completed` and no output,
and the duration appears, right-aligned, only from one second. As in Claude
Code, every tool call is followed by one blank line.

```text
● Read src/agenthicc/tui/workspace/appender.py:480-560

● $ uv run pytest tests/unit -q                                   2.4s
  └ 1,284 passed, 3 skipped

✗ $ npm test  in objective-create-a/                     exit 1 · 8.1s
  │ FAIL src/App.test.tsx
  │   ● renders learn react link
  │     Unable to find an element with the text: /learn react/i
  └ 41 more lines · ctrl+t to expand

● Edit src/app/main.py  +12 −3

✾ Worked for 1m 15s | 10:20 AM
```

- **Narrow rows.** A command or text target is cut at its end
  (`$ git status && echo …`) and a path in its middle; the quiet detail is
  shown whole, cut only when at least 16 cells fit, and otherwise dropped.

- **Summaries.** A command shows the command itself (`$ npm test`); a leading
  `cd … &&` becomes the quiet `in objective-create-a/`, and a multi-line script
  shows its first line and `+N lines`. Paths are relative to the workspace and
  shortened in the middle (`src/…/appender.py`) so the file name always shows.
  Searches read `"TODO" in src/ → 14 matches`, listings
  `src/agenthicc/ → 23 entries`, git calls `status → 3 changed`, memory reads
  `memory: "deploy notes"` (never raw JSON), and fetches the host and path.
  MCP tools read `server · tool` and their first string argument.
- **Commands** add one result row: a recognised test summary (pytest,
  jest, vitest, cargo, go test) or the last line of the output.
- **Failures** expand: the `danger` `✗`, the exit code or error code, the
  last 8 lines of the output (where errors are) and the expand hint.
- **Running and waiting** keep their words: `running`, `ready`, `waiting`,
  `timed out`, `cancelled`.
- **Edits** show `● Edit path  +12 −3` and the diff, at most 20 rows. Each
  contiguous change block shows at most six changed rows; longer blocks keep
  their first and last three rows around one `...` omission row.
- **Exploration groups** ([exploratory calls](exploratory-tool-calls.md))
  collapse to one row, `● Explored 9 files, 3 searches`, with the targets as
  muted detail.

The detail level sets how much more is shown:

```toml
[ui]
tool_detail = "compact"   # compact | normal | verbose
```

`normal` adds a four-line preview of successful reads and commands, and
`verbose` prints the whole bounded output (the first 8 and last 32 lines of a
call, with the gap marked) and the exploration group's individual calls.
`/details` cycles the level for the session, and `/details verbose` sets it.
The change applies to the next tool call; rows already printed are never
re-rendered, so the scroll buffer stays an append-only log. `Ctrl+T` opens the
[transcript view](#navigation-the-transcript-view-fullscreen-and-rewind) on the
last tool call, with its whole stored output (TUX-09).

Tool events carry data, not markup: the summary, a bounded and redacted
projection of the arguments, the duration in milliseconds, the bounded output
and the exit and error codes. Every colour is applied when the row is drawn, so
a theme change restyles history too. Session logs written before TUX-06 are
migrated once, as they are read. A plugin tool can supply its own summary;
see [tool summaries](plugins.md#transcript-summaries).

### Notices

Every error, warning and info line in the scroll buffer is one component,
`tui/workspace/notice.py: Notice(severity, title, body, actions)` (TUX-08):

```text
 ✗ No API key for anthropic.
   Set ANTHROPIC_API_KEY, or run /model to switch provider.

 ! MCP server is unavailable; continuing without its tools.   /mcp

 ✓ Context refreshed · 12,400 tokens · 3s
```

| Severity | Marker | Token | Used for |
|---|---|---|---|
| `error` | `✗` | `danger` | turn failures, a required MCP server, a command error |
| `warning` | `!` | `warning` | retries, an optional MCP server, a refused command |
| `info` | `·` | `muted` | recovery, model changes |
| `success` | `✓` | `success` | results the user asked for ("Theme: dark"), a finished compaction |

The title wraps under itself, the body sits below it in `muted`, and the
commands a notice suggests follow the title. With ASCII glyphs the markers are
`x ! . +`; with `screen_reader` they are words (`Error:`, `Warning:`, `Note:`,
`Done:`), so a severity never depends on a glyph or a colour. Screen-reader
announcements are printed exactly as their text, with no marker.

Notices are **persistent** when something happened in the conversation: they
are printed into the scroll buffer. **Transient** notices are confirmations and
FYIs ("Do not disturb on", "The diagnostics log is empty."): a line under the
status row that the screen removes by itself. There is one drawing path, the
stacked `notification` lines, whoever raises the notice:

- `ConversationStore.notify_transient(message, duration=2.0)` stacks a line of
  free text (callers write their own glyph, such as `⚠`).
- `ConversationStore.notify(severity, text)` stacks the same kind of line, led
  by the severity's glyph (`✗ ! · ✓`, so a severity never depends on colour),
  with the same 2 second timer. It also sets `ConversationStore.transient_notice`
  for the screen-reader announcer, which says it once, with the severity as a
  word, and writes it to the session's diagnostics log as an info-level line, so
  `/logs` shows what flashed past.
- While a dialog (an approval, a question or any overlay) owns the screen, a
  `notify` notice is held and drawn, with its normal timer, when the dialog
  closes. An `error` is always drawn at once.

Slash commands report through `CommandContext.notify(severity, text, body=...,
actions=...)`: a one-line `info` or `success` is a `notify` notice when the
session has one, so `/logs` on an empty log shows "The diagnostics log is
empty." for two seconds; errors, warnings and anything with a body are printed
as a persistent notice.

Pressing Ctrl+C once on an idle composer clears the draft and shows "Press
Ctrl+C again to exit." for 3 seconds. A second Ctrl+C within those 3 seconds
exits; one that comes later only arms the exit again, and any other key clears
the hint at once.

### Turn failures

A failed turn's `error` event names a fixed **kind** and agenthicc's own copy
for it; the provider's exception text is never shown or persisted (the session
JSONL, workflow checkpoints, headless JSON and background rows all carry the
copy). `runners/failure_kinds.py: classify_turn_failure(exc, provider)` reads
the exception's type, HTTP status and provider error code; for a missing key,
where the SDK has neither, it matches a fixed allow-list of SDK message
prefixes, tested against the installed SDKs.

| `kind` | Message (example) | Action |
|---|---|---|
| `missing_credentials` | No API key for anthropic. | Set ANTHROPIC_API_KEY, or run /model to switch provider. |
| `rejected_credentials` | anthropic rejected the API key (ANTHROPIC_API_KEY, profile work). | Set a valid key, or run /model to use another provider. |
| `rate_limited` | Rate limited by anthropic. | Wait 40 s, then send the message again. |
| `overloaded` | anthropic is overloaded. | Send the message again to retry. |
| `context_too_long` | The conversation is longer than opus-4.8's context. | Run /compact, then send the message again. |
| `model_not_found` | anthropic has no model named claude-x. | Run /model to choose another model. |
| `billing` | anthropic refused the request for billing reasons. | Check the anthropic account's plan and credit. |
| `network` | Cannot reach api.anthropic.com. | Check the network or proxy, then send the message again. |
| `timeout` | anthropic did not answer in 600 s. | Send the message again to retry. |
| `cancelled` | (an interrupt; no error row) | |
| `provider_protocol` | anthropic sent a response the SDK could not read (a non-conforming provider or proxy?), raised at anthropic/lib/streaming/_messages.py:522 in accumulate_event. | Check the provider and its base_url, then run /logs for the traceback at ~/.agenthicc/logs/<session>.log. |
| `internal` | The turn failed unexpectedly (TypeError at anthropic/lib/streaming/_messages.py:522 in accumulate_event). | Run /logs to see the diagnostics log at ~/.agenthicc/logs/<session>.log. |

An event from an older log has no `kind` and renders its stored message.

An `internal` failure names where it was raised (`module.py:LINE in function`, the innermost
frame, with no exception text or values) and the error event keeps `raised_at` and
`caused_by` (the types that led to it). The full traceback, redacted of credentials, is
appended to that session's diagnostics log, an owner-only file, so `/logs` shows what the
message points at. A classified failure writes no traceback, except `provider_protocol`.

`provider_protocol` is an `AttributeError`, `KeyError`, `TypeError` or `ValueError` raised
inside a provider SDK (`anthropic`, `openai`, `litellm`, `ollama`) while it read a response, for
example a provider or proxy that omits the usage fields the SDK requires. It is not retried:
the same provider answers the same way, so neither retry budget is spent on it. An error
raised in agenthicc's or lauren-ai's own code stays `internal`, even when an SDK frame sits
further out. Every owner reports the same identifiers: the error event, the headless
`{"type": "error"}` line, a failed turn's exception (which a workflow checkpoint and a
detached worker read through its message) and the `turn_failed` journal record (`raised_at`)
carry `kind`, `raised_at` and `caused_by`, never exception text.

What else reaches the diagnostics log, all redacted and bounded, and none of it in the
transcript:

- One line per scheduled retry (`retry scope=transport provider=anthropic attempt=2/10
  delay=3.5s error=ReadTimeout at httpx/_exceptions.py:12 in map_exceptions`): provider,
  attempt, delay, exception type and raise site. A provider-step retry names the type only.
- A failure that agenthicc swallows on purpose and that hides a real fault (a browser that
  would not close after a failed turn, a rollback callback that raised, a usage subscriber, a
  workflow claim or checkpoint that could not be read or released) is recorded once per
  session and site, as a warning line plus the traceback.

`/status` shows the `Conversation log` (the session's event file) and, once it exists, the
`Diagnostics log` that failure messages and `/logs` refer to.

A failure that was retried first says so in its message, whatever its kind:
`Rate limited by openai; gave up after 10 attempts over 17m 15s (121
requests).` The attempts and requests are those of the
[retry episode](#retries) the failure ended, counted from its events. The episode
leaves no row of its own: the failure block is the one notice. The action is
unchanged.

A rejected key (HTTP 401 or 403) names the key and the profile, so the block says
what to fix: the environment variable it was read from (`ANTHROPIC_API_KEY`,
`ANTHROPIC_AUTH_TOKEN`, a profile's `api_key_env`), or `configured key` when the
key is set in the configuration, and `profile default` when no profile is active.
Only the name is shown, never the value. A request the provider refuses with a
4xx other than 429 is retried at most `[execution] irrecoverable_error_max_retries`
times (default `1`), because a rejected credential does not fix itself while the
turn waits: the second request is the only one that can succeed, after a token
refresh.

### Diagnostics log

While the TUI is live, anything a library writes to `sys.stderr`, and every
Python warning, goes to the session's diagnostics log,
`~/.agenthicc/logs/<session>.log`, instead of being printed between frames.
The first stray write of a session shows the transient notice
"Diagnostics were written to the log · /logs". `/logs` opens the log in the
[transcript view](#navigation-the-transcript-view-fullscreen-and-rewind) (lines,
search, copy; `q` closes it). The log is installed right after the
first frame. Child processes capture their own stderr (MCP `stderr_tail`,
`tools/exec`), and a unit test checks that no subprocess a session starts
inherits fd 2. `agenthicc --debug` keeps stderr and warnings on the screen.

## Modes

The selectable mode cycle is **Safe → Plan → Yolo → Safe**. Safe is the default:
read, search, and git-read tools run directly, while writes, git changes,
commands, network access, and unannotated tools require approval. Plan is
read-only and hard-blocks those capabilities. Yolo preserves the former Auto
behaviour: tools run without per-action approval.

`Auto` (Yolo), `Guard` and `Ask` (Safe), and `Review` (Plan) remain accepted as
non-displayed compatibility aliases. `Debug` is not an alias and is rejected.
Replay remains an internal state used during session replay and is not
selectable through `/mode` or cycling.

Press Shift+Tab to cycle modes when the input backend is interactive. Workflow
availability is derived from the workflow registry. `/mode [name]` performs an
explicit switch and reports the canonical choices for an unknown name.

## Input and triggers

`UnifiedInputSession` enters raw mode once and dispatches each key through the
active capability list. IDLE supports triggers, history, cursor movement,
paste, mode cycling, and submission. STREAMING reduces the capability set so
the user can send messages into it, edit the queue, or interrupt an active
turn while keeping every editing key.

### Key bindings

Keys are not hard-coded (AGX-13). Each key resolves, once per keystroke, to a
named action in the composer's context — `composer.submit`, `composer.newline`,
`composer.interrupt` … — and the hint row shows the applicable contextual
actions' labels from the same registry (`agenthicc.tui.actions`), so it can no
longer advertise a key that does nothing. An action can depend on the
composer's conditions (`running`, `paste`, `paste_at_cursor`): Esc deletes a
condensed paste when the cursor is right after it and interrupts a running turn
otherwise; Ctrl+C interrupts a running turn and starts the double-press exit
when idle. What an interrupt does depends on what is running, and the hint row
says so (see [Esc and Ctrl+C](#esc-and-ctrlc)).

| Key | Action | When |
|---|---|---|
| Enter | `composer.submit` — send; while a turn runs, the message joins it at its next tool call | always |
| Ctrl+J, Shift+Enter | `composer.newline` | always |
| Alt+Enter, Ctrl+Enter | `composer.newline_alt` — a line break | always |
| `/`, `@` | command picker, mention picker (fixed) | always |
| Ctrl+V / Esc | expand / delete a condensed paste | a paste is condensed (Esc: cursor right after it) |
| Esc | `composer.interrupt` — stop the turn; pause a workflow run | a turn is running |
| Ctrl+C | `composer.cancel` / `composer.quit` — stop the turn; stop a workflow run / exit | running / idle (press twice within 3 s) |
| Ctrl+D | `composer.eof` — exit | idle, empty prompt |
| Delete, Ctrl+D | `composer.delete_forward` — delete the character under the cursor | non-empty prompt |
| Ctrl+A / Ctrl+E, Home / End | line start / end; pressed again, start / end of the whole prompt | always |
| Alt+B, Ctrl+← / Alt+F, Ctrl+→ | `composer.word_left` / `composer.word_right` | always |
| Ctrl+W, Alt+Backspace | `composer.delete_word_back` (into the kill ring) | always |
| Alt+D | `composer.delete_word_forward` (into the kill ring) | always |
| Ctrl+K | `composer.kill_to_end` — to the line end (into the kill ring) | always |
| Ctrl+U | `composer.clear` — to the line start; at the start, everything | always |
| Ctrl+Y | `composer.yank` — insert the last kill | always |
| Ctrl+Z / Ctrl+Shift+Z, Alt+Z | `composer.undo` / `composer.redo`, by edit group | always |
| Ctrl+R | `composer.history_search` — reverse history search | always |
| Ctrl+P | `composer.palette` — open the command palette; on a non-empty prompt, the previous prompt | always |
| Ctrl+X Ctrl+E (or Ctrl+X alone) | `composer.external_editor` — edit in `$VISUAL`/`$EDITOR` | always |
| Ctrl+L | `composer.redraw` — repaint the live region | always |
| ←→, ↑↓, Backspace | cursor, history, delete | ↑↓ history idle only |
| ↑ | `composer.queue_focus` — select a queued message | running, empty prompt, a message is queued |
| Shift+Tab | `composer.mode_cycle` | always |
| Ctrl+G, ← | `agents.open_hub` — open the agents hub over the conversation | ← only on an empty prompt |
| Ctrl+O | `subagents.focus` — move to the subagent panel | while the panel is shown |
| Tab | `composer.accept_suggestion` — put the suggested command in the prompt | empty prompt that suggests a command, idle |
| Tab | `agents.cycle` — talk to the next primary agent | otherwise |

Word motion is Unicode-aware: letters, digits and `_` form words, and path
separators stop, so Ctrl+W on `src/agenthicc/tui` deletes `tui`. Consecutive
kills join in the kill ring as in readline; consecutive typing is one undo
group (at most 200 groups are kept). Ctrl+Z replaces nothing: raw mode already
disables job-control suspend.

Shift+Enter and Ctrl+Enter are distinct keys only where the terminal reports
them. In kitty, WezTerm, Ghostty and foot (outside tmux/screen) the session
pushes the kitty keyboard protocol's "disambiguate" mode (`CSI > 1 u`) on
entering raw mode and pops it (`CSI < u`) on leaving — including around the
external editor — so `CSI 13;2u` arrives as Shift+Enter. Every CSI-u key decodes
to the key a legacy terminal sends for it (Ctrl+A stays Ctrl+A). The Windows
console reports Enter's modifiers directly. Elsewhere use Ctrl+J or Alt+Enter:
most terminals send Shift+Enter and Ctrl+Enter as a plain Enter, which sends
the prompt. The footer therefore shows `Ctrl+J newline`.

**Pickers.** The `/`, `$` and `@` pickers have no text of their own: the
trigger is the text from the trigger character to the cursor. A picker handles
only navigation and choice (the `picker` context: ↑/↓, Ctrl+P/N, PageUp/PageDown,
Tab, Enter, Esc); every other key edits the prompt and the picker follows it.
Ctrl+U, Ctrl+W, Ctrl+A/E, ←/→, paste and undo therefore work with a picker
open; when the cursor leaves the trigger, or the trigger character is
deleted, the picker closes. In the `/` picker, press Enter on a fully typed
command like `/tools` to run it with its default arguments. Type a space after
the name to browse arguments, or type a prefix such as `/tools r` to see
matching completions like `/tools reload`. If the command requires an
argument, Enter adds a space and leaves the picker open. Choosing a suggestion
for an incomplete command places it in the prompt for review or continues into
argument completion when available. Tab only completes. In the `@` picker,
Enter inserts the path and a second Enter sends the prompt. Enter with no match
sends the prompt as typed. In the Ctrl+P palette, Enter runs the item.

**History search.** Ctrl+R shows a search row above the prompt
(`(search) git rebas▌   3 of 41 · Ctrl+R older · Enter use · Esc cancel`). It
matches earlier prompts by substring, case-insensitively, newest first, on any
line of a multi-line entry. Ctrl+R again is older, Ctrl+S newer; Enter or →
puts the match in the prompt to edit (it is not sent); Esc leaves the draft
exactly as it was.

**External editor.** Ctrl+X then Ctrl+E (or Ctrl+X alone, after 300 ms)
writes the prompt to a private temporary file (mode 0600) in the session's
directory under `~/.agenthicc/sessions/`, hands the terminal to `$VISUAL`,
`$EDITOR` or `vi`, and loads the file back with the cursor at the end. A
non-zero exit keeps the draft and says so.

**Queued messages.** A message sent while a turn runs shows above the prompt,
one muted row each (at most three, then `+N more`), marked with an arrow and
`at next tool`. It reaches the model without waiting for the turn to end: the
running turn takes it at its next tool call, one message per call, in the order
typed, whether that turn is a direct reply or a workflow phase. If the turn ends
first, what is left is sent as the next turn. A command or skill (`/…`, `$…`)
is routed locally, not sent to the model, so it waits for the end of the turn
and runs then. ↑ on an empty prompt selects the newest row (the `queue`
context): ↑/↓ move, Enter moves the message back into the prompt to edit, Delete
or Backspace removes it, Esc returns to the prompt.

← opens the hub only when the prompt is empty. If the prompt was just emptied
by Backspace, Ctrl+U or history recall, the first ← says "Press ← again to open
agents" instead, so a key held down to delete text does not open it by
accident. In a rebinding, `left_on_empty` names that gesture.

Every screen has a context: `composer`, `picker`, `search` and `queue` (the
composer's pickers, Ctrl+R search and queued rows), `agents` (operations on an agent),
`agents.list`, `agents.peek` and `agents.detail` (the hub's list, peek panel
and detail view), `transcript`, `subagents`, `overlay` and `dialog` (every
decision dialog: approvals, plan review and questions, see
[Decision dialogs](#decision-dialogs)); `global` actions apply everywhere.
`agents.list` and `agents.detail` inherit `agents`, and `agents.peek` inherits `agents.list`, so an agent operation such as
`agents.stop` works in all three. A key bound in a context shadows the same key
inherited from a parent, which is how `y` approves in the hub without
affecting anything else. The subagent panel (Ctrl+O) uses `subagents` and a
worker's transcript `transcript` — see [Subagents](subagents.md#the-subagent-panel).
`/keybindings` lists every context's actions.

Rebind them in `~/.agenthicc/keybindings.toml` (`AGENTHICC_KEYBINDINGS`
overrides the path). A value is a key, a list of keys, or `"none"`:

```toml
leader = "alt+x"           # optional: enables "<leader>a" two-step bindings (not Ctrl+T)
leader_timeout_ms = 2000

[composer]
"composer.newline" = ["alt+enter", "ctrl+j"]
"composer.clear" = "none"

[agents]
"agents.stop" = ["c", "ctrl+k"]

[agents.list]
"agents.search" = ["/", "ctrl+f"]
```

Edits apply at once in running sessions. An edit that names an unknown
action, binds two actions that can apply together to one key, or does not
parse is not applied: the defaults stay in effect and a notice says why.
A file that already binds a key one of the TUX-04 editing actions now uses by
default (Ctrl+K, Alt+Enter …) keeps its binding: the default action gives the
key up, and a notice and `/keybindings` say so.
`/keybindings` creates the file (every action listed, commented out) and shows
the effective bindings and where each comes from; `agenthicc keybindings
edit` opens the file in `$VISUAL`/`$EDITOR` from the shell.

The decoder knows the whole keyboard on POSIX and Windows: Ctrl+A–Z, Alt+key,
Shift/Alt/Ctrl with arrows, Home and End, Delete, Insert, F1–F12, focus
reports, and SGR mouse reports. A key nothing binds is ignored — before AGX-13,
Ctrl+letters, Alt combinations and unknown sequences arrived as Esc.

### Esc and Ctrl+C

Both keys send `InterruptAgentCommand` (Esc as `pause`, Ctrl+C as `cancel`);
`TUISession.handle_interrupt` is its only consumer. The hint row is computed
from what is running (`interrupt_context` and `interrupt_hint` in
`agenthicc.tui.actions`), takes the keys from the keymap so a rebound key reads
correctly, and lists Ctrl+C only where it does something Esc does not. The
table is printed from `INTERRUPT_EFFECTS`, which records what the code does in
each context (a test keeps this page equal to it):

| Running | Hint row | Esc | Ctrl+C |
|---|---|---|---|
| A plain turn | `Esc stop` | Stops the turn. | Same as Esc. |
| A workflow run | `Esc pause run · Ctrl+C stop run` | Pauses the run at its phase; a message or `/workflow resume` continues it. | Stops the run and saves it as stopped; a message or `/workflow resume` continues it. |
| Subagents in the foreground | `Esc stop turn and agents` | Stops the turn and aborts its subagents (`parent_cancelled`). | Same as Esc. |
| Subagents in the background | `Esc stop turn (agents keep running)` | Stops the turn; the background subagents keep running. | Same as Esc. |

An interrupt never touches the message being typed: type `abc` while a turn
runs, press Esc, and the composer still holds `abc`. On an idle composer the
first Ctrl+C clears the draft only after putting it on the input history and
the undo stack (the up arrow and Ctrl+Z bring it back) and says so:
`Draft cleared; up arrow restores it. Ctrl+C again to exit.`

Esc in a workflow run prints one persistent row, `⏸ goal_flow paused at Clarify
(attempt 4 of 5). Send a message to continue, or /workflow resume.`, and a
resume prints `▶ goal_flow resumed at Clarify; attempt budget restored (1 of
5)`. A run paused while its phase's subagents are still running says `It
resumes when its subagents finish` and does so on its own, with a resume row
ending `after its subagents finished`. Ctrl+C in a run prints `goal_flow stopped at Clarify … /workflow resume
<id>`: the run is saved as stopped and resumes the same way. Under
`screen_reader` the rows carry the words `Paused:`, `Resumed:` and `Stopped:`
instead of glyphs, and the hint row is the plain sentence the announcer reads.

### Every key on one page

`?` on an empty prompt, or `/shortcuts`, opens a pager (a scrollable dialog,
`tui/workspace/overlays/shortcuts.py`) listing every key in every context,
generated from `DEFAULT_ACTIONS` plus your `keybindings.toml`:

```text
Composer
  Enter                  Send the prompt; while a turn runs it joins the turn at its next tool call · default
  Ctrl+Q                 Undo the last edit (typing in one run is one edit) · your keybindings
Pickers
Dialogs
Transcript view
Agents hub
```

The groups are the composer (with its history search, queue and subagent
panel), the pickers, the dialogs, the transcript view and the agents hub; an
action is listed once, under its own context. A row says when the key applies
in words (`while a turn runs`, `when the prompt is empty`), never as an
internal flag, and whether the binding is the `default` or `your keybindings`.
Long descriptions wrap under their key. The key is the action
`composer.shortcuts`, so it can be rebound; where nothing can show the page
(the answer box of a dialog), `?` is just a character. The hint row ends with
`? shortcuts` while the prompt is empty, and so does the status line.

### Pickers and the command palette

One component, `tui.workspace.picker.Picker`, draws every list you choose from:
the `/`, `$` and `@` pickers, the Ctrl+P palette and the `/model`, `/mode` and
`/agent` pickers.

```text
 ❯ /co
   ─ Suggested ──────────────────────────────────────────────
 ▌ /compact        Summarise the conversation to free context
   /config         Open configuration editor
   ─ Session ────────────────────────────────────────────────
   /commands       List all registered commands with their source
                                                         1 of 3 · ↑↓ tab enter
```

- The selected row has an accent bar and background. The characters you typed
  are bold in the accent colour. A muted rule heads each group. A key binding
  is right-aligned (`/agents  ctrl+g`), and it is the key you have bound, not
  the default.
- Descriptions wrap with a hanging indent, two rows at most. Below 60 columns a
  description goes on its own row, and no row is wider than the terminal.
- A row that cannot run now is dimmed, with the reason under it
  (`not available while a turn runs`). The footer reads `N of M` and the keys.
- The list uses up to `min(12, rows / 3)` rows and never covers the composer.

**The `/` picker.** Matching is fuzzy over the name, the aliases and the
description. The order is: exact name or alias, name prefix, alias prefix, the
name's characters in order, then a description word (`/summar` finds
`/compact`). Ties go to the command you run more often, then more recently, in
this project; the counts live in `~/.agenthicc/state/command-usage.json`
(`AGENTHICC_COMMAND_USAGE` overrides the path) and hold only command names, counts and
times. With nothing typed the list is grouped: **Suggested** (your five most
used), **Session**, **Agents**, **Workflows**, **Configuration**, then
**Skills**, **Plugins** and **MCP**. An alias is not a row of its own: typing
`/bg` or `/detach` ranks `/background` first, and its row says
`(aliases /bg, /detach)`.

**The `@` picker.** A directory row starts with `▸` and shows its entry count; a
file row starts with `·` and shows its size; the path is muted and the file name
plain, with the matched characters bold. Files you mentioned in this session and
files `git status` reports as changed come first, and with nothing typed they
are the whole top of the list. Entries `.gitignore` ignores are left out unless
you type their exact name. `git status` runs on a worker thread when the session
starts and at most every two seconds after, never on the event loop, and only
the first 100 rows are measured, so typing stays smooth in a 10,000-file
project. A listing holds at most 200 rows: type to narrow it.

**The command palette.** Ctrl+P on an empty prompt opens a centred modal (60 %
of the width, between 60 and 100 columns) with a search field. It lists every
command, every key action that has a binding (`Open agents hub  ctrl+g`,
`Cycle mode  shift+tab`) and every theme, in the same groups as the `/` picker.
Enter runs the item: a command that needs an argument is put in the prompt for
you to finish, and one with argument completions (`/workflow`) lists them in the
same modal. Esc closes it. On a non-empty prompt Ctrl+P keeps its history
meaning.

**`/model`, `/mode`, `/agent`.** With no argument each opens a picker.

- `/model` lists the providers (each with its default model and the current
  one) and your saved `[providers.*]` profiles. A row shows the context window
  and whether the credentials resolve: `✓`, or `✗ set ANTHROPIC_API_KEY`. A
  row without credentials is dimmed and cannot be chosen until the variable is
  set. Choosing a row applies it **from the next turn**, without a restart: the
  session builds a new transport through the same factory it used at start-up,
  and the conversation shows `◆ model → gpt-4o (from next turn)`. If a turn is
  running the change waits for it to end. Press `s` after choosing to save it
  as the default (`[execution] provider` and `model`, or `profile`). `/model
  openai gpt-4o [--save]` applies directly. No credential value appears in the
  notice or in any event.
- **Models an endpoint serves (PRD-266).** Typing `/model ` completes the providers and
  saved profiles, then `refresh` and `cache`. Once the first word is a profile (or the
  active provider, when `[execution] base_url` is set), the composer completes the model
  ids that endpoint lists with `GET {base_url}/models`. The list is fetched the first time
  it is needed, in the background and with that profile's own credential and `base_url`:
  never at start-up, and never while a key is pressed. Rows appear when the fetch ends.
  `Tab`, or `Enter` on a highlighted row, places `/model PROFILE model-id` in the composer
  and changes nothing; the model changes when you submit it, from the next turn.
  `/model PROFILE other-model` runs `other-model` on that profile's endpoint and key
  (before PRD-266 the model after a profile name was ignored).
- **Lists are cached.** A list is kept for the session and for 24 hours in
  `~/.agenthicc/model_catalog.json` (next to your configuration, never in the project): the
  profile name, provider, endpoint host, the ids and a timestamp, and nothing else.
  `/model cache` shows each list's age and size. `/model refresh [profile|all]` fetches
  the named profile, every profile, or the active one again; a failed refresh keeps the last
  good list. `refresh`, `cache` and `all` are never model ids.
- **`/model MODEL-ID`.** A single word that is neither a provider nor a profile is looked up
  across your profiles. If one serves it, the session switches to that profile and model; if
  several do, a picker lists them with their endpoint hosts and nothing changes until you
  choose; if none does, you get the same `Unknown provider or profile` error as before. A
  provider or profile name always wins over a model id.
- **When an endpoint cannot be listed**, `/model` shows its built-in list and one line per
  profile per session, such as `Models for work: the endpoint refused the request (401);
  using the built-in list.` The causes are a profile with no `base_url`, an unset
  credential (the line names the variable, never its value), a connection, TLS or timeout
  failure, an HTTP error or redirect, an answer that is not JSON or has no model list, no
  usable ids, more than 300 ids, or an answer over 1 MB. A failed list is not retried while
  you type; `/model refresh` retries it. The request goes to the `base_url` you configured,
  with the destination policy for model-chosen URLs not applied (it would refuse local
  Ollama and internal gateways), and a redirect is not followed, so the key never reaches
  another host. Not every provider answers `GET {base_url}/models`; one that does not
  simply lands on its built-in list.
- `/mode` lists Safe, Plan, Yolo and plugin modes with a one-line summary.
- `/agent` lists the primary agents (AGX-09); `/theme` is described under
  [Themes and glyphs](#themes-and-glyphs).

### Themes and glyphs

Every colour on screen comes from a semantic token of the active theme
(`agenthicc.tui.theme`): `text`, `muted`, `subtle`, `frame`, `accent`,
`user_bg`, `success`, `warning`, `danger`, `info`, `agent`, the
diff tokens and the three mode badges. No other module names a colour, and
`tests/unit/test_theme_tokens.py` enforces that (TUX-01).

Tokens carry meaning, not hue: failures are `danger`; anything waiting for you
is `warning`; running work and progress are `info`; finished work is
`success`; subagent identity is `agent`; metadata is `muted`; the composer's
frame — its box or its two rules — is `frame`, agenthicc's brand yellow
(the light theme darkens it to stay readable on white), and so is the `❯` of the
prompt it frames; every other rule and border is `subtle`. The Safe, Plan and
Yolo badges (`✓ Safe`, `◆ Plan`,
`❯❯ Yolo`; `+`, `*` and `>>` with ASCII glyphs) use `mode_safe`, `mode_plan`
and `mode_yolo`. In list views the selected row is marked by an `accent` bar
(`▌`) and bold text; a selection never gets a background, in the agents hub
(and its answer form), dialogs, the subagent panel, the transcript view, `/help`, the
pickers and the `/config` menu alike. Renderers read the theme each time they draw, so a
`/theme` switch recolours them on the next frame.

```toml
[ui]
theme = "auto"    # auto | dark | light | high-contrast | ansi | <custom name>
glyphs = "auto"   # auto | unicode | ascii
```

- **`auto`.** At start-up the TUI asks the terminal for its background
  colour (OSC 11), followed by a device-attributes query (DA1) that every
  terminal answers. The query runs only on an interactive terminal, with
  echo off. It reads until the DA1 answer arrives, at most 500 ms, so a slow
  reply over SSH is never printed as `^[]11;rgb:…`. Without an answer it
  uses `COLORFGBG`, and then `dark`.
- **`ansi`.** Uses only the 16 terminal palette colours, so it follows your
  terminal's own scheme.
- **`high-contrast`.** Meets WCAG AAA (7:1) for body text.
- **`NO_COLOR`.** When set, it wins: every colour is removed, and bold, dim and
  reverse remain.
- **`glyphs = "auto"`.** Picks `ascii` only when the terminal output
  encoding is not UTF, the same test Rich uses for its box characters.
  `TERM` is not consulted, because many Unicode terminals report `linux`.
  `screen_reader = true` always uses `ascii`. The `unicode` set
  uses only characters found in DejaVu Sans Mono, Noto Sans Mono, Menlo,
  Consolas and Cascadia Mono, and never emoji.

`/theme` opens a picker that previews a user message, a tool row, a diff and
the status line in each theme. Enter applies the highlighted theme at once,
without a restart, and `s` saves it as `[ui] theme` in your user
configuration. `/theme light --save` does the same without the picker.

A custom theme is a TOML file in `.agenthicc/themes/<name>.toml` (project) or
`~/.agenthicc/themes/<name>.toml` (user). The project file wins. It sets any
subset of tokens over a built-in base:

```toml
extends = "dark"          # dark | light | high-contrast | ansi
syntax_theme = "monokai"  # any Pygments style, for code and diffs
[tokens]
accent = "#ff79c6"
user_bg = "#202233"
```

An unknown token or an invalid colour is reported with the file and line,
for example `themes/acme.toml:3: unknown token 'acent'`. The session then
starts with `auto`. `agenthicc config show` prints the effective theme and
glyph set.

### Accessibility and the mouse

```toml
[ui]
screen_reader = false   # no spinners or box drawing; state changes also printed as sentences
reduced_motion = false  # keep the layout, replace animation with a static ●
mouse = "auto"          # "auto": the agents hub and the fullscreen layout; "on": also inline; "off": never
```

### Terminal integration

```toml
[ui]
notify = "auto"         # "auto" | "osc" | "bell" | "off": tell you when you are away
window_title = true     # keep the window title current; false never writes it
hyperlinks = "auto"     # "auto" | "on" | "off": OSC 8 links on paths and URLs
editor_links = ""       # "vscode" | "cursor" | "idea" | "zed": open linked files there
```

- **Notifications.** The TUI turns on focus reporting (`CSI ? 1004 h`) through
  the terminal backend and turns it off on exit. When the terminal is
  **unfocused** (or focus is unknown and the request has run for more than
  30 s) it raises one notification when a request ends after more than 10 s,
  when a turn fails, and when an approval or question opens, for example
  `fix flaky test: done in 1m 12s`. A request you interrupted yourself does
  not notify. `auto` uses `OSC 9` (`OSC 777` on terminals that prefer it, such
  as foot), `osc` always `OSC 9`, `bell` the terminal bell and `off` nothing;
  text is stripped of control characters. One routing table in
  `tui/notifications.py` makes a foreground approval and a background session
  that needs you the same moment, so you never get two.
- **Window title and progress.** The title reads `<state glyph> <session title>
  · agenthicc` (`✿ fix flaky test · agenthicc`, `◆ …` while it waits for you,
  `(2)` added when other sessions need you), is written at most once a second,
  and the terminal's own title is restored on exit. `OSC 9;4` progress is
  indeterminate while a turn works, shows the error state for a few seconds
  after a failure and is cleared at the end; during compaction it is
  determinate only while the compaction reports measured progress. It is sent
  only where the terminal draws it (Windows Terminal, ConEmu, Ghostty) and
  never to anything but a terminal, under `--headless` included.
- **Clickable paths.** With `hyperlinks = "auto"`, workspace paths in tool
  rows, diff headers, notices and the transcript view, and URLs in the
  assistant's text, are OSC 8 links in terminals known to open them (iTerm2,
  kitty, WezTerm, Ghostty, foot, Alacritty, Windows Terminal, VS Code, VTE
  terminals) and not under `screen_reader`, `TERM=dumb` or tmux before 3.4;
  `FORCE_HYPERLINK=1` forces them on. A file link is `file://<workspace>/path`;
  with `editor_links` it is the editor's own URL (`vscode://file/…:LINE`).
  Only a path that exists is linked. With links off, a Markdown link prints as
  `text (url)`. The one helper is `tui/terminal/hyperlinks.py`
  (`Hyperlinks.for_state(app_state)`), which the transcript view uses too.

With `screen_reader`, the status line uses commas instead of separators and
words instead of arrows and meters, the composer and dialogs have no frame,
nothing animates, and each change — the agent thinking, running a tool,
finishing or failing, a dialog waiting for a decision, a notification, a mode
switch — is printed once as a plain sentence in the scroll buffer. A dialog's
sentence is its title, summary, reason and option count, for example "Run a
command: npm test. Safe mode asks before running commands. 4 options." Between
turns the status line is announced too, only when it changes: "Idle. Opus 4.8.
Context 12 percent."
A transient status-line notice is announced too, with its severity as a word
("Done: Theme: dark"). Announcements are not written to the session's event log. With
`mouse = "on"`, the wheel moves the composer's cursor through a tall prompt;
`"off"` never writes a mouse-reporting sequence. `NO_COLOR` is respected.

ESC cancels the active turn and immediately returns the input pipeline to IDLE,
even while asynchronous task cleanup is still finishing. This keeps the
normal double-Ctrl+C exit sequence responsive after an interrupt on Windows.

Current triggers include:

- `/` — command picker backed by the unified command registry (see
  [Pickers and the command palette](#pickers-and-the-command-palette));
- `$` — skill-only picker backed by discovered skill records;
- `@` — project file/mention picker;
- Ctrl+P on an empty prompt — the command palette;
- trigger selection may update the input buffer or submit immediately.

The `@` picker accepts path-like fragments, including `./`, `../`, absolute
paths, `~`-prefixed paths, and platform-native `/` or `\\` separators. A
second `@` is a delimiter rather than part of the path, so accidental `@@`
input remains ordinary text. The same boundary rule is used when submitted
messages are parsed into file, directory, glob, URL, or unresolved mentions.
Submitted messages use a conservative candidate policy: an existing bare file
or directory is accepted, while an unresolved bare identifier such as
`@bookTicker`, `@depth20`, or `@100ms` remains ordinary text. Missing targets
must use explicit path evidence such as `@./missing.py`, `@docs/missing`, or a
glob. Mentions inside Markdown inline code and fenced code blocks are also
literal, so pasted protocol and source examples do not trigger reads.

Large bracketed pastes stay behind a single `[Pasted text #N ...]` composer
placeholder while the user edits the input. Ordinary typing, whitespace,
newlines, cursor movement, and history navigation do not expand the paste or
redraw its full contents. Use `Ctrl+V` when the full pasted text should be
shown. Backspace deletes typed suffix text one character at a time. When the
cursor is immediately after the pasted placeholder's closing `]`, Backspace
deletes the entire hidden paste; at other cursor positions it deletes one
hidden character at a time while keeping the placeholder condensed. Enter
submits the remaining original contents and edits. `Esc` also deletes the
entire hidden paste only when the cursor is immediately after its placeholder;
with a different cursor position, `Esc` keeps its normal mode behavior.
`Home` and `End` operate on the visible one-line projection rather than the
hidden payload's internal newlines. Typing after `Home` inserts before the
placeholder; typing after `End` inserts after it, without corrupting the
payload-to-placeholder range.

While the agent is responding, submitted input is classified before it enters
the session queue. Local read-only commands and run controls can execute
immediately; ordinary requests, skills, mutations, and workflow actions show
their queue position and wait in FIFO order. The slash picker labels the same
outcomes, so picker selection and manual typing cannot disagree. `/effort LEVEL` is one of those run controls: it changes the reasoning effort at once and
the running turn uses it from its next provider request, whereas `/effort save`
writes the configuration file and waits its turn. On Anthropic a changed
effort invalidates the provider's prompt cache for the rest of the conversation,
so the next request pays full input price. `/usage`
shows the current local token/cost snapshot without sending a message to the
agent. The status line compacts large token totals for scanning (for example,
`↑230M ↓1.5M`, with `≈` in front when the usage is partial) and shows them only
when the provider reported usage; `/usage` and `/status` remain the exact-value
views and are not affected by display rounding. Unavailable usage and an
unknown cost are absent from the status line, never shown as a known zero;
`/status` says "not reported by <provider>". With `screen_reader`, token counts
are spoken as exact integers ("about 230,044,280 tokens in, 1,506,692 out").
`/config` immediately opens the configuration
overlay, including during a response, while its edits remain local to the overlay
until saved. `/cancel`/`/interrupt` share the Ctrl+C cancellation owner, and
`/bg`/`/background` use the background-session control plane.

### Resumed transcript

When the TUI is opened with an existing session, it mounts the Live workspace
before reading transcript history. It then loads a strict-bounded recent page
and renders it in chronological order. The default page is limited to 20
complete turns, 128 events, 128 KiB of serialized event data, and 16 KiB per
event. `[behaviour] resume_transcript_turns = 0` removes only the turn limit;
the hard page limits still apply. See the
[configuration guide](configuration.md#resume-transcript-size) for tuning and
hard maxima.

The same renderers are used for old and live turns, tool completions, errors,
and assistant responses. Each event is drawn with its own stored time, never the
time of the resume, and the history opens with
`── replayed from 2 Nov 05:04 · 827 events ──`. `/replay
SESSION_ID` shows another session the same way. This is presentation-only replay: the events are not
appended to `ConversationStore` and therefore are not written to
`conversation.jsonl` a second time. Accepted user messages for input-history
navigation are projected from the same bounded page; the resumed input editor
does not scan the transcript a second time. Provider memory, usage, and
workflow state continue to restore through their existing durable stores.

The initial preview is bounded before rendering. Individual over-limit events
appear as markers, and malformed tail records are skipped. Use `/history` (or
`Ctrl+T`) to open the [transcript view](#navigation-the-transcript-view-fullscreen-and-rewind)
over the whole log: it reads older events a bounded page at a time, jumps
between turns and searches. Nothing it shows is appended to live scrollback;
newly arriving events retain their normal order. `--continue`,
`--resume SESSION_ID`, `agenthicc attach`, and the session-manager attach path
share this same TUI bootstrap.

Use `/startup` to inspect payload-free durations for session context, first
frame, transcript page read, input-history projection, transcript rendering,
interactive-input readiness, and the agent runtime that loads after the first
frame (provider-journal restoration and the provider itself).
For repeatable large-log measurements without provider credentials, run
`uv run python scripts/bench_resume_transcript.py --events 100000 --samples 5`;
use `--tool-event-every 1 --large-event-bytes 0` for an all-tool-event log.

When a tool approval, plan review, or `ask_user()` question is pending, the
status line changes from the animated Thinking state to a stable
`◆ Waiting for you`.
The Thinking duration is the total wall-clock time for the outer user activity:
it continues across internal LLM turns and workflow phases and ends only when
the activity returns to IDLE. Resize redraws do not derive a new timestamp
directly; while a prompt owns the terminal, the tick retains the activity
start point without publishing a timer redraw every 50 ms. The older per-turn
active-work clock remains available for turn-level telemetry and waiting-modal
behavior. When the activity returns to IDLE, the scroll buffer emits a compact
completion recap after the final turn. Each turn of a second or more reads
`✾ Worked for 1m 5s | 10:20 AM`, ending with the local time it finished.
The request's total, `✾ Done in 2m 5s across 3 turns | 10:22 AM`,
follows only when it adds something: after several turns, or when it is
longer than the one turn. The total spans the outer user activity across
internal turns and workflow phases; it is not model-only time or the sum of
the visible turn rows.
Durations use whole-second `s`, `m`, and `h` units. One blank row separates the
recap from subsequent scrollback or the persistent live status block.

A turn that ran tools or edited files adds one muted line under its row
(TUX-10), from what the turn's own events say:

```text
✾ Worked for 1m 12s | 10:20 AM
  └ 6 tools · edited 3 files +34 −8

✾ Interrupted after 22s | 10:20 AM
  └ 2 tools ran · nothing was changed

✾ Stopped after 8s | 10:20 AM
  └ nothing was changed
```

An interrupted turn (Esc or Ctrl+C) says so, and says `nothing was changed`
only when no write tool succeeded; a failed turn reads `Stopped` and its
error is printed above. A turn shorter than 5 s that ran no tool has no row,
and a request that ended interrupted or failed prints no `Done in` total. The
conversation store writes these numbers on the `turn_complete` event
(`tools`, `files`, `added`, `removed`, `wrote`, `failed`, `interrupted`;
`tui/turn_summary.py`), so a replay and the transcript view print the same rows.

The Windows backend uses `ReadConsoleInputW` so Shift+Tab preserves its
modifier. POSIX raw mode is a no-op for non-TTY file descriptors and restores
the previous terminal state on exit.

## Navigation: the transcript view, fullscreen and /rewind

The scrollback is append-only (AGX-11), which keeps native scrolling, selection
and copy. Three things in TUX-09 reach what scrolled past.

### The transcript view

`Ctrl+T` (in the composer, also while a turn runs), `/history`, `/logs` and
`/rewind` open one full-screen view in the alternate screen. It is entered from
the composer through the same terminal handoff as the external editor, so the
prompt, the cursor and the history are exactly as they were when you leave:
`q`, `Esc` or `Ctrl+T` return.

```text
 Transcript · fix flaky scheduler test · 14 turns                         q close
 ──────────────────────────────────────────────────────────────────────────────
  12 ❯ why does test_due_cursor fail on DST days?
     ● Read schedules/recurrence.py:80-140
     ✗ $ uv run pytest tests/unit/test_recurrence.py -q              exit 1 · 3.2s
 ▌   │ E   AssertionError: 2026-03-29 02:30 not in …                   [expanded]
     │ … 80 lines omitted
     ● Edit schedules/recurrence.py  +6 −2
  13 ❯ run the whole schedules suite
 ──────────────────────────────────────────────────────────────────────────────
  ↑↓ move · Enter expand · [] turns · / search · y copy · e pager
```

- **What it shows.** Every item is drawn by the scrollback's own renderers
  (TUX-06): `compact` for the rest, `verbose` and the call's arguments for the
  item you expanded. Nothing is cut with an ellipsis: a long command, a long
  line of output and a long argument wrap under a hanging indent (the
  scrollback keeps one row per call). A user message the scrollback condenses
  (more than 12 lines) expands with Enter too. User turns are numbered from 1. Events that print nothing
  in the scrollback (token counts) are not items; a compaction shows its result
  row (`✓ Context refreshed · 849 tokens · 3s`), not its start.
- **Opening points.** `Ctrl+T` opens on the last tool call, selected and
  expanded (the `ctrl+t to expand` footer under a tool row). `/history` opens
  at the end with nothing expanded. `/logs` opens the diagnostics log as plain
  lines (no turn structure; `WARNING`/`ERROR` lines count for `{` and `}`).
  A decision dialog's `Ctrl+T` opens the call's full arguments or diff, and
  `Esc` returns to the dialog.
- **Keys** (the `transcript_view` context; rebind them in `keybindings.toml`):

  | Key | Does |
  |---|---|
  | `↑` `↓`, `j` `k`, PgUp/PgDn, Home/End (`g`/`G`) | move between items |
  | `[` `]` | previous and next user turn |
  | `{` `}` | previous and next failure, approval problem or error |
  | Enter | expand or collapse the tool's full output, diff or arguments (up to 64 KiB, then "output truncated at 64 KiB"); on a [retry episode](#retries), each of its attempts |
  | `/` | search; Enter runs it |
  | `n` `N` | next and previous hit (hits are highlighted in `accent`) |
  | `y` | copy the item's plain text |
  | `e` | open the item's text in `$PAGER`, or `$EDITOR` read-only |
  | `q`, Esc, `Ctrl+T` | close |

  The mouse wheel scrolls it when `[ui] mouse` allows.
- **Search** is a substring, case-insensitive unless the query has capitals,
  over user text, assistant text, tool summaries and stored output. It runs in
  a worker thread in 1 MiB chunks, so a 100 MB log never stalls the keys; the
  footer reads `searching…`, then `hit 3 of 17`.
- **Copy.** `y` writes an OSC 52 sequence holding the base64 of the item's plain
  text (no colour codes), which reaches the clipboard of the machine the
  terminal runs on, over SSH too. On `TERM=linux` or `dumb` it runs `pbcopy`,
  `wl-copy`, `xclip`, `xsel` or `clip.exe` instead. At most 74,994 bytes are
  copied (the footer says "cut to fit").
- **Following.** A log that is still being written is followed while the last
  item is selected.

### Fullscreen layout

```toml
[ui]
layout = "inline"   # inline (default) | fullscreen
```

`/fullscreen` switches the layout for the session without losing the draft. In
`fullscreen` the session runs in the alternate screen: the transcript is a
scrolling pane (the view's engine, following the tail), the welcome header is
its first item, and the composer frame and status line are docked below it.
Anything printed straight to the console (a command's listing, a notice) shows
in the pane at the place it was printed.

- **Scrolling.** PgUp/PgDn, Shift+↑/↓ and the mouse wheel (`[ui] mouse` `auto`
  turns reporting on in this layout; `off` keeps native handling) scroll the
  pane. Scrolling up stops following and the last pane row reads
  `↓ 3 new · End to follow`; `End` follows again (with the pane at its end,
  `End` keeps its composer meaning, the end of the line).
- **On exit** (`/fullscreen` again, or the end of the session) what the normal
  screen has not seen is printed to it in `compact` form, so the terminal's
  scrollback still holds the conversation.
- **Cost.** Only the rows on screen are rendered, from a bounded cache of
  rendered items, so a 10,000-event session scrolls inside the frame budget.
- **Accessibility.** `screen_reader = true` forces `inline`; `/fullscreen` says
  so. A screen reader follows the scrollback better than a repainted pane.
- Inline stays the default and the baseline. The transcript view works in both.

### /rewind

`/rewind` opens the transcript view selecting user turns only. Enter on turn N
asks, in a decision dialog, to **Edit and resend from here** or **Copy the
prompt**. The first forks the conversation: a new session gets turns 1 to N-1
(the log and the model's memory up to that point) and turn N's text in its
composer, and the session continues there. The original session is never
changed. Files are **not** restored: only the conversation is forked, and the
dialog says so. When the model's memory cannot be matched to the turn (an old
journal) the fork keeps the log and says that the model starts without it.

## Overlays and approvals

The workspace can show help, command and skill listings, configuration and
trigger-picker overlays, and the decision dialogs for tool approvals, plan
review and questions.
`/commands` and `/skills` build their listings from the live command/skill
registries and keep the results in the overlay rather than appending them to
the conversation scroll buffer. Approval requests are stored in reactive state
and route to the overlay registry in `TUISession`, which gives each dialog
the session's keymap, `screen_reader` setting, mode, composer context and
workspace scope (`DialogSettings`).

The `/ps` background-terminal overlay is a responsive paginated projection.
`Workspace` measures the Live layout and gives the active overlay its
available width and height through `OverlayHost`; the terminal overlay uses
that viewport to reserve its table header, bounded detail area, and footer.
It renders only the current page, preserves selection by terminal ID across
refreshes and resize, and uses `PageUp`/`PageDown`, `Home`, and `End` for
navigation. Overlay viewport delivery is an optional no-op hook on the base
`Overlay` contract so existing overlays remain compatible. The interactive
view is presentation-only: the terminal manager remains the source of truth,
and `/ps --json` still returns all owned records.

An overlay must not write directly to the terminal outside the workspace. It
should update its state/callback and let the workspace redraw. New approval
kinds need an overlay class, registry entry, and tests for approve/reject,
cancel, and terminal resize behaviour.

### Decision dialogs

Tool approvals, workspace-access approvals, plan review and `ask_user`
questions share one frame, `Dialog` (`tui/workspace/dialog.py`, TUX-07):

```text
 ╭─ Run a command ──────────────────────────────────────────────── Safe ─╮
 │                                                                       │
 │  in objective-create-a                                                │
 │  $ npm ci && npm test                                                 │
 │                                                                       │
 │  Safe mode asks before running commands.                              │
 │                                                                       │
 │ ▌ 1  Yes                                                              │
 │   2  Yes, and allow commands for the rest of this turn                │
 │   3  Yes, and allow commands this session                             │
 │   4  No, and tell the agent what to do instead                        │
 │                                                                       │
 ╰─ ↑↓ choose · Enter confirm · Esc no ──────────────────────────────────╯
```

- **Title and badge.** A verb phrase, never a tool's internal name; the badge
  is the mode, or the subagent worker that asks (`o` opens its transcript).
- **Body.** It explains the action: the whole command, syntax-highlighted and
  wrapped (a `cd X &&` prefix or a `cwd` argument reads "in X"); for
  `write_file`, `patch_file`, `apply_diff` and `batch_write`, a diff against
  the current file read inside the workspace, with `+N -M` per file, and a
  new file's first 40 lines marked "new file"; paths and sizes for delete,
  move and copy; the method, host and path of a network call and the
  `network_allow_list` entry that admits it (or that none does); the exact
  targets, workspace root and mode of a workspace-access approval (never its
  raw arguments); and a key/value table for MCP and plugin tools. A long
  body scrolls with `↑ N more` / `↓ N more`, and `Ctrl+T` opens the full
  arguments or diff in the transcript view (Esc there returns to the dialog).
  Nothing is redacted more or less than before.
- **Reason.** One muted line from the mode, capability or workspace boundary
  that asked ("Safe mode asks before running commands.").
- **Options.** `1`–`9` choose and confirm, `↑↓` (or `j`/`k`) and Enter as
  well; `y`, `a`, `A` and `n` remain aliases for an approval (`n` denies at
  once). "No, and tell the agent what to do instead" opens the embedded
  composer in the dialog; what you type is returned to the model with the
  denial (the tool result's `error` and `user_instructions`).
- **Esc is the safe exit.** It denies an approval; folds the plan review to
  one line with the plan still pending (Enter reopens it); and steps back,
  then cancels, in questions.
- **Size.** The width is `clamp(cols − 4, 60, 120)`, centred above 124
  columns; the height is at most the overlay area, and a short body shrinks
  the dialog with no empty viewport.
- **Screen readers.** With `[ui] screen_reader = true` the dialog draws no
  box, and opening it announces one sentence, for example "Run a command: cd
  objective-create-a && npm ci && npm test. Safe mode asks before running
  commands. 4 options."

Keys come from the `dialog` keymap context, so `~/.agenthicc/keybindings.toml`
can rebind them (`[dialog] "dialog.details" = "ctrl+e"`), and `/shortcuts`
lists them. A `leader` key only shadows a plain binding of the same key in
the contexts that have two-step bindings, so a dialog keeps a key the composer
uses as its leader. `Ctrl+T` opens the transcript view in the composer, so it
cannot be the leader.

**Plan review** shows the rendered plan in the body and offers "Approve and
run in Safe mode", "Approve and run in Yolo mode", "Keep planning" and
"Reject, with feedback" (a request without execution modes offers
"Approve"). Tab adds a note to any choice through the embedded composer.

### Reading long `ask_user` questions

The questions dialog is titled "The agent asks". With several questions the
body shows `Question 1 of 3`, and `←`/`→` move between them. A long question
scrolls in the body: `[` and `]` move one line, Page Up/Page Down a page.
There is no countdown: when a timeout is configured the reason line reads
"Answer within 5 min.".

When entering an `Other` answer, the input is the main composer embedded in
the overlay (`EmbeddedComposer`):

- paste (including condensed large pastes), Shift+Enter/`Ctrl+J` newline,
  the readline editing keys (word motion, kill and yank, undo/redo), Ctrl+R
  history search, Ctrl+X Ctrl+E (the editor takes the session's terminal)
  and history all work;
- `@` opens the mention picker, and mentions are resolved into the answer as
  they would be in a message;
- `/` opens the command and skill picker. A submitted command runs under the
  waiting turn's busy policy instead of becoming the answer: `/usage` runs
  at once, `/cancel` cancels the turn, and queued-only commands are refused
  with a notice. Text such as `/etc/hosts` that is not a command is an
  ordinary answer;
- Esc closes an open picker first, then returns to the options, keeping what
  was typed.

The pickers render inside the dialog, so the questions stay mounted.
Page Up/Page Down scroll the question by one page while `[` and `]` remain
ordinary answer characters. Question text is
rendered literally, so model text such as `[red]` is not interpreted as Rich
markup. Scrolling and resizing change presentation state only; the answer
payload and approval response remain unchanged.

## Slash commands

The canonical command definitions are in `commands/builtins.py`. Stateful
commands such as `/workflow` and `/compact` are intentionally intercepted by
`TUISession` because they need session fields. The legacy completion constants
and `CommandRegistry` in `tui/input/completions.py` are compatibility adapters
over the canonical registry; new commands must not be added there.

Every built-in command belongs to a group the `/` picker and the palette show:
`Session`, `Agents`, `Workflows`, `Configuration` or `MCP` (`Command.group`;
`commands.command.COMMAND_GROUPS` lists them with `Skills` and `Plugins`, the
default for a command that names none). `/background` carries the aliases
`/bg` and `/detach`, `/cancel` has `/interrupt`, and `/model` has `/models`: an
alias is a name for the same command, not a second row.

`/shortcuts` (TUX-10) opens the same page as `?` on an empty prompt, see
[Every key on one page](#every-key-on-one-page).

`/release-notes` and `/resume` (TUX-03) are ordinary registry entries: the first
is a `menu_factory` command that returns a `ReleaseNotesOverlay`, the second
opens the agents hub's History tab through `CommandContext.open_agents_hub`.

Skills use the `$skill-name` or `$alias` trigger and are deliberately excluded
from the `/` picker. `/skills` and `/skills reload` remain slash commands for
inspecting and refreshing skills. The removed `/skill-name` spelling is not
dispatched, even if a stale skill record is manually present in a registry.

## Testing UI changes

- Test conversation and signal mutations as unit tests.
- Test `ScrollBufferAppender._flush_batch()` with a fake or captured Rich
  console for new event renderers.
- Test input capabilities with synthetic `Key` values.
- Test workspace startup/shutdown and non-TTY input in integration tests.
- Inspect frames with `workspace._build_lines()` and
  `live_region.lines_text()`; feed a forced-terminal console's output to
  `pyte` to check what the terminal shows. Frames are capped to the frame
  interval, so wait with `tests.tui_frames.settle_frames()` before asserting on
  `LiveRegion.update` calls.
- Test terminal backends with pure key-decoding cases on Linux and actual
  interactive behaviour where the platform is available.

Avoid asserting against the old `render_frame_ansi` or `screen.buffer` contract;
those belong to the removed prompt-toolkit implementation.

## Try it

The TUI itself is interactive-only, so verify the pieces it composes from a
plain shell. The version line comes from the side-effect-free parser:

```bash
PYTHONPATH=src python -m agenthicc --version
```

```text
agenthicc 0.1.0
```

The slash-command registry the TUI completes and dispatches from is a plain
list literal, so its size is a stable fact:

```bash
PYTHONPATH=src python -c "
import ast, pathlib
tree = ast.parse(pathlib.Path('src/agenthicc/commands/builtins.py').read_text())
for node in ast.walk(tree):
    if isinstance(node, ast.AnnAssign) and getattr(node.target, 'id', None) == 'BUILTIN_COMMANDS':
        print('BUILTIN_COMMANDS entries:', len(node.value.elts))
"
```

```text
BUILTIN_COMMANDS entries: 23
```

That count is *not* the whole command surface: `/background` (alias `/bg`) is
injected separately by the background integration, and `/create-commands` comes from a bootstrap skill.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| A project slash command is missing right after launch | Extension discovery is deferred until after the first TUI frame | Wait for the shell phase to be `ready`, then `/commands reload` |
| `/workflow` or `/compact` appears in the picker but errors when run | Both are registry entries with `handler=None` on purpose | They are intercepted in `TUISession.route()` so they can reach session-local state; they are listed so the picker can display and complete them |
| A command the docs mention does not autocomplete | It is not in `BUILTIN_COMMANDS` and is not injected | Check the source of truth for the command: `BUILTIN_COMMANDS`, the background integration for `/background`, or bootstrap skills for `/create-*` |
| Output is garbled or the layout breaks after a resize | A stale frame from a partial render | Redraw, and report it — rendering is Rich Live based, so a broken layout is a bug rather than a terminal limitation |
| The UI looks frozen during a long turn | The animation frame is intentionally quiet while idle or while a prompt owns the terminal | Check `/status` and `/ps`; use `Esc` to cancel the awaited operation if the turn is genuinely stuck |
| `Esc` did not stop the thing you wanted | It cancels the terminal currently being awaited | Use `/stop <terminal-id>` to stop one exact owned process group |
| A modal overlay is dismissed accidentally | Approvals and overlays capture input | Answer the overlay deliberately; a grant now applies only to the scope you choose |
| Input pastes as multiple submissions | Bracketed paste handling | Use the paste state the input panel maintains rather than sending raw newlines |
| The first frame takes a long time on a slow network or big store | That is exactly what progressive startup prevents | The first frame should not wait on MCP, browsers, or history replay. If it does, inspect `/startup` for a phase that is loaded synchronously |
| Sessions from an older runtime generation do not appear | Two indexes exist | `sessions list` merges the historical project-local index with the current user-wide TUI index by design |
| "Diagnostics were written to the log" appears | A library wrote to stderr or raised a warning while the TUI was live | `/logs` shows it; run with `--debug` to see such output on the screen instead |

### Which `AppState` am I looking at?

There are two types with that name. The TUI's reactive container lives in
`tui/conversation_store.py` and holds conversation turns, scroll events,
token/cost/activity signals, input buffer and paste state, the active runtime
mode, overlay and approval state, and workflow progress. The frozen kernel
model (`agenthicc.kernel.AppState`) holds intents, workflows, tasks, agents,
tools, hooks, settings, and policy. Terminal-only state belongs in the
reactive container and must never be written to the event log.

```bash
PYTHONPATH=src python -c "import agenthicc.kernel as k; print(k.AppState.__module__)"
```

```text
agenthicc.kernel.state
```

If your traceback names a `tui` module for `AppState`, you are holding the
reactive store, not the kernel state.

### A feature is invisible after a restart

`TUISession` and workflow runners emit kernel events for durable domain changes
and update reactive signals for immediate presentation. If a change survived in
the session but not after restart, it was written to the reactive side.
Consolidating this boundary is open work, so state which model is
authoritative and how replay behaves before adding a field to either.
