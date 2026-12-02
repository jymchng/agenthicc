# Troubleshooting

Work outside-in: reproduce, read the structured error, then narrow. Most
problems here are configuration or expectation mismatches rather than defects.

## Start with these three

```bash
agenthicc --version           # is the CLI reachable at all?
agenthicc config validate     # is the configuration accepted?
agenthicc mcp doctor --json   # is every configured MCP server healthy?
```

All three are read-only. `mcp doctor` prints `[]` when no servers are
configured, which is success, not silence.

!!! warning "There is no `agenthicc doctor`"
    Diagnostics are subcommand-scoped. For provider or configuration problems
    use `agenthicc config validate`; for MCP use `agenthicc mcp doctor [NAME]`.
    A bare `agenthicc doctor` fails with `invalid choice: 'doctor'`.

For a clean error without the TUI, run headless:

```bash
agenthicc --headless --workflow code_plan < /dev/null
```

## What a failed turn tells you

A failed turn prints one error notice: what went wrong and what to do next.

```text
 ✗ No API key for anthropic.
   Set ANTHROPIC_API_KEY, or run /model to switch provider.
```

The message names a fixed failure **kind**. The provider's own error text is
never shown or saved, because it can contain prompts or secrets.

| Kind | Typical cause | What to do |
|---|---|---|
| `missing_credentials` | No key in the environment or the profile | Export the variable named in the message, or `/model` |
| `rejected_credentials` | HTTP 401/403 | See [Provider authentication failures](#provider-authentication-failures) |
| `rate_limited` | HTTP 429 | See [Rate limits](#rate-limits) |
| `overloaded` | HTTP 5xx/529 | Send the message again |
| `context_too_long` | The prompt exceeds the model's context | `/compact`, then send again |
| `model_not_found` | HTTP 404 on the model | See [Model not found](#model-not-found) |
| `billing` | HTTP 402, `insufficient_quota`, low credit | Check the provider account |
| `network` | Connection, DNS or TLS errors | Check the network or proxy |
| `timeout` | No answer within `timeout_s` | Send again, or raise `timeout_s` |
| `provider_protocol` | The provider or a proxy sent a response the SDK could not read | Check the provider and its `base_url`; `/logs` has the traceback. It is not retried |
| `internal` | Anything else | `/logs`, then report it |

Headless runs print the same kind as a JSON line before the result line:

```json
{"type": "error", "kind": "missing_credentials", "message": "No API key for anthropic.", "action": {"hint": "Set ANTHROPIC_API_KEY, or run /model to switch provider.", "commands": ["/model"]}, "session_id": "…", "workflow": "code_plan", "run_id": "…"}
```

The error line also carries `raised_at` and `caused_by` (where it was raised and the
types that led to it; never exception text) when they are known. The
`WorkflowRunCompleted` line carries `error_kind` and the same message in `error`.

## Stray output and the diagnostics log

**Symptom:** the status line says "Diagnostics were written to the log · /logs".

A library wrote to stderr, or Python raised a warning, while the TUI was on
screen. The output went to `~/.agenthicc/logs/<session>.log` so it could not
corrupt the transcript. Run `/logs` to read it. To see such output on the
screen while debugging, start with `agenthicc --debug`.

## Provider authentication failures

**Symptom:** the provider rejects the request with an auth error.

**Fix:**

```bash
agenthicc config show               # inspect the resolved provider
```

Check that the `api_key_env` name in your profile matches the variable you
actually exported, and that the variable is present in *this* shell. Use
`--set-secret execution.api_key_env=ANTHROPIC_API_KEY` to point at an env var
without writing the key to disk.

## Model not found

**Symptom:** the provider rejects the model id.

**Fix:** override for one run with `--set execution.model=<model>`, then fix the
profile's `model` in config once you know the right id. Confirm what resolved
with `agenthicc config show`.

If this happens during a workflow, the invalid request is not retried. When a
typed workflow context was already attached, the run is paused with its
current phase, run ID, conversation, and checkpoint intact. Correct the model
or provider configuration, then resume the saved run rather than starting a
new workflow:

```text
/workflow resume <run-id>
```

The same recovery path is used by `agenthicc --resume <run-id>` and
`agenthicc --continue`. A diagnostic-only message means checkpointing was not
possible; in that case the framework will not claim that the run is safely
resumable.

## Rate limits

**Symptom:** `429` responses.

**Fix:** transient requests use a one-hour timeout by default; the active stream
is retried with exponential backoff and a provider `retry_after` hint is
honored. Tune it in the execution settings:

```toml
[execution]
timeout_s = 3600
transport_max_retries = 10
transport_retry_base_delay_s = 1.0
transport_retry_max_total_s = 600   # 0 = retry with no time limit
llm_sdk_max_retries = 2
irrecoverable_error_max_retries = 1
```

An HTTP 400 such as an unsupported model is not a transient transport error,
so it uses `irrecoverable_error_max_retries`, not `transport_max_retries`.
After that bounded budget is exhausted, the provider error still propagates to
the workflow owner; a supported workflow is paused at the same phase and can
be resumed after correcting the provider configuration.

!!! danger "`timeout_s` is the provider timeout"
    It governs the LLM request. `turn_timeout_s` is the separate turn deadline.

## Configuration is rejected

**Symptom:** agenthicc refuses to start, or a value is silently ignored.

**Fix:**

```bash
agenthicc config validate
```

The validator names the offending key. Common causes: an unknown `provider`, an
invalid `model`, a profile missing `base_url`/`api_key_env`, or a section
misspelled — notably `[behavior]` instead of the real `[behaviour]`.

## My change had no effect

**Symptom:** an edit to `agenthicc.toml` or `--set` does not apply.

**Fix:** confirm which file was actually read. Precedence is defaults → user
`~/.agenthicc/agenthicc.toml` → project `.agenthicc/agenthicc.toml` →
`AGENTHICC_*` env vars → `--set`. The project file wins over the user file, and
a `--config` path replaces the search entirely. See
[Configuration](02-configuration.md).

## Session resume problems

**Symptom:** `--resume <id>` shows nothing, or the wrong transcript.

**Fix:**

```bash
agenthicc sessions list          # confirm the id
agenthicc sessions show <id>     # inspect the session
```

**Symptom:** `/detach` says the old background worker stopped but it cannot
prove foreground ownership.

**Fix:** agenthicc now attempts to reclaim the same session-owner lease only
when it can prove the recorded worker is dead (or its process identity no
longer matches). Queued dispatches, live workers, and unverifiable ownership
remain protected. Reopen the intended session with `agenthicc --continue` or
`agenthicc --resume <session-id>`, then retry `/detach`. If the error persists,
another live process may own that session; close that process or wait for it to
exit rather than deleting the owner file. Changing the model with `/model` does not transfer
session ownership; it applies from the next turn without a restart.

If the recent preview is too short, raise `[behaviour] resume_transcript_turns`,
`resume_transcript_max_events`, or `resume_transcript_max_bytes` within their
hard caps. `resume_transcript_turns = 0` disables only the turn-count cap; it
does not request an unbounded startup replay. Use `/history` to browse older
events on demand. Transcript display and model context are separate: these
settings do not truncate or delete provider conversation history.

**Symptom:** a recurring prompt does not run after restarting agenthicc.

**Fix:** this is intentional. Loop records are durable, but a new process does
not start scheduled work automatically. Reattach the same session explicitly
with `agenthicc --resume <id>` or `agenthicc --continue`, then inspect it with
`/loop status`. If the loop is paused, use `/loop resume`; if it is terminal,
create a new loop. Missed intervals are coalesced into one pending iteration.

**Symptom:** `/loop` reports that it is unavailable or headless mode returns
`loop_interactive_required`.

**Fix:** recurring loops are a TUI-only feature. Run the command in an
interactive session; use a CLI/background job or an external scheduler for
headless automation. A loop cannot contain arbitrary shell commands, unknown
slash commands, or another `/loop` command.

**Symptom:** `/loops` shows a job but Enter does not start it in this TUI.

**Fix:** check the Session column. A job belonging to another live session is
protected by the owner lease and must be run from that session. An unowned
foreign job is marked due so `--resume <session-id>` or `--continue` can run it
without losing its conversation or workflow state. Jobs in the current session
wake immediately when the session is idle.

## MCP server problems

**Symptom:** a configured server exposes no tools, or a tool call fails.

**Fix:** work the ladder and stop at the first failure:

```bash
agenthicc mcp list --json        # is it configured, and in which file?
agenthicc mcp doctor --json      # dependency and transport health
agenthicc mcp refresh NAME       # re-read the catalogue
```

`mcp list --json` prints the `path` of the file it read — that is the single
most useful field when a server you added "is not there". A *tool* problem
cannot be fixed by editing a tool allow-list if the *connection* is failing.

!!! note "The transport-alias trap"
    The CLI accepts `stdio`, `ws`, `websocket`, `streamable`, and `http`; the
    runtime accepts `stdio`, `streamable_http`, `sse`, and `ws`. Check which
    layer produced the error before editing the config.

Note that a bare `agenthicc mcp` opens the manager UI rather than printing a
status summary — use `mcp list` or `mcp doctor` for a non-interactive answer.

## A tool or command is missing

**Symptom:** a project tool or slash command is not available.

**Fix:** project extension discovery is deferred until after the first TUI
frame. Wait for the shell phase to become ready, then `/tools reload` or
`/commands reload`, and check the phase report with `/startup`.

## TUI paste and mode issues

- Pastes stay behind a `[Pasted text #N ...]` placeholder — `Ctrl+V` reveals the
  full text, `Esc` after the `]` discards it.
- `/mode Debug` is rejected. Only Safe → Plan → Yolo and the aliases
  `Auto`/`Guard`/`Ask`/`Review` are valid.
- A still animation frame is not a hang: the frame is intentionally quiet while
  a prompt owns the terminal. Check `/status`.

## A prompt blocks an unattended run

**Symptom:** a headless run appears to hang.

**Fix:** headless denies by default, so an outside-workspace request with no
operator fails closed rather than prompting forever. Supply an explicit
scope-aware approval adapter, or run with `--dangerously-skip-permissions`
inside a sandbox you control. Plan still hard-blocks side effects.

## Related

- [Configuration →](02-configuration.md)
- [FAQ →](13-faq.md)
- Depth: [Fact base](../reference/fact-base.md) · [CLI reference](../reference/cli.md)
