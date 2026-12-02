# Configuration

Configuration is loaded by `agenthicc.config.load_config()` and converted into
typed settings dataclasses.

## File discovery and precedence

The effective configuration is merged in this order, from lowest to highest
priority:

1. built-in defaults;
2. the first existing user candidate: `~/.agenthicc/agenthicc.toml`,
   `~/.agenthicc/.agenthicc.toml`, or `~/.agenthicc.toml`;
3. the first existing project candidate: `.agenthicc/agenthicc.toml`,
   `.agenthicc/.agenthicc.toml`, `agenthicc.toml`, or `.agenthicc.toml`;
4. `AGENTHICC_<SECTION>_<FIELD>` environment variables and provider shortcut
   variables such as `OPENAI_MODEL`;
5. repeated CLI `--set section.field=value` overrides.

Tables merge recursively. Scalars and lists in a higher-priority layer replace
the lower value. Config files may use `extends` for explicit parent files;
cycles are rejected.

Background notification security is a deliberate exception to ordinary
project-over-global precedence: project files may enable local notices, but
webhook destinations are accepted only from user-global configuration or an
explicitly selected `--config` file. Only that trusted source can enable
private/loopback webhook addresses. Webhook signing secrets are referenced by
`AGENTHICC_WEBHOOK_*` environment-variable names, a namespace separate from
provider and session-service credentials. See the [background notification
guide](background-sessions.md#background-notifications-and-webhooks).

Inspect the result with:

```bash
uv run agenthicc config show
uv run agenthicc --set execution.provider=ollama config show
uv run agenthicc config profiles
uv run agenthicc config validate
```

For one-off secret-backed settings, use `--set-secret PATH=ENV_VAR`. The right
side is an environment-variable name; its value is resolved only when the
provider client is built. This keeps the credential out of the command-line
arguments, configuration output, checkpoints, and cassettes:

```bash
export MODAL_KEY="..."
uv run agenthicc \
  --set-secret execution.default_headers.Modal-Key=MODAL_KEY
```

`--set-secret` supports nested paths such as
`execution.request_options.extra_headers.Modal-Key` and
`execution.api_key`. Missing variables and malformed paths fail validation
with an actionable error. Existing `--set` remains a plaintext value
override and is unchanged.

Review the source of `config.py` when adding a setting: a dataclass field is
not automatically loaded from TOML until `_dict_to_config()` handles it. This
is a known improvement item for tool and validation settings.

## Generated project template

`agenthicc init` creates `.agenthicc/.agenthicc.toml`. It is intentionally
fully commented, so the file parses as an empty TOML document and cannot
silently change runtime behavior. The template includes the typed scalar
settings and commented examples for dynamic tables such as:

- `[providers."profile-name"]` and its headers/request options;
- `[[tools.mcp_servers]]`;
- `[memory.context_windows]`;
- `[subagents]` routing defaults and model restrictions; and
- `[agents."agent-name"]` and `[workflows."workflow-name"]`.

Uncomment and edit only the settings needed by the project. Existing files are
preserved by `agenthicc init`; pass `--force` only when replacement is
intentional. The legacy `agenthicc config init` command remains available for
projects that use the older active `.agenthicc/agenthicc.toml` path.

## Provider settings

```toml
[execution]
provider = "anthropic" # anthropic | openai | ollama | litellm | chatgpt
model = ""             # empty uses the provider default
base_url = ""          # useful for Ollama or compatible endpoints
api_key = ""           # prefer environment variables
effort = ""            # reasoning effort for top-level turns; empty sends none
```

`effort` is a ladder value (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`) or
`custom:<string>`, which sends `<string>` to the provider as `reasoning_effort` exactly as
written. It applies to the session's own turns, not to subagents (see
[`[subagents] default_effort`](#subagents)), and an empty value sends nothing. The command
line (`--effort`) and the TUI (`/effort`) override it for a process or a session, and
`/effort save` writes it here; see [Reasoning effort](../reference/cli.md#reasoning-effort).
`--set execution.effort=high` sets it for one run. Before this setting existed that override was
accepted and ignored.

Where the value is put in the request depends on the provider: with `provider = "anthropic"` it
is an extra top-level body field, `"reasoning_effort": "<value>"`, which an Anthropic-format
gateway (`base_url`) may honour and Anthropic's own API may reject; with `openai` and `chatgpt`
it is the provider's own reasoning-effort parameter. A configured `request_options.extra_body`
is kept; a `reasoning_effort` inside it is replaced by the effort while one is set. The table is
in [Where the value goes in the request](../reference/cli.md#where-the-value-goes-in-the-request).

For repeatable deployments, use a named profile. Profiles are the portable
connection boundary for workflows: `code_plan`, `create_workflow`, custom
workflows, and spawned subagents inherit the active profile without workflow
code needing provider-specific branches.

```toml
[execution]
profile = "modal_kimi"
max_output_tokens = 32768
transport_max_retries = 10
irrecoverable_error_max_retries = 1
transport_retry_max_total_s = 600
llm_sdk_max_retries = 2

[providers.modal_kimi]
provider = "openai"                 # OpenAI-compatible, including Modal
model = "moonshotai/Kimi-K3"
base_url = "https://your-endpoint.modal.run/v1"
api_key_env = "MODAL_API_KEY"
timeout_s = 3600.0                   # one-hour provider request deadline
temperature = 0.3
top_p = 0.95
max_completion_tokens = 16384

[providers.modal_kimi.default_headers]
"Modal-Key" = { env = "MODAL_KEY" }

[providers.modal_kimi.request_options.provider]
reasoning_effort = "none"

[providers.modal_kimi.request_options.extra_body]
vendor_trace = true
```

### OpenCode Go and session-aware gateways

OpenCode Go requires every request in a conversation to carry the same
`x-opencode-session` value. Agenthicc automatically binds that header to its
stable session conversation ID for the official endpoint, so no
`session_header` setting is required:

```toml
[execution]
profile = "opencode_go"

[providers.opencode_go]
provider = "openai"
protocol = "opencode-go"
model = "kimi-k3"
base_url = "https://opencode.ai/zen/go/v1"
api_key = { env = "OPENCODE_API_KEY" }
timeout_s = 3600.0
```

The header value is not a secret and should not be entered in TOML. agenthicc
fills it from the current session's conversation ID when the session-owned
lauren-ai transport is created. The same value is reused for direct turns,
workflows, subagents, retries, compaction, `--continue`, and `--resume`. A new
session gets a new identity; resuming a saved session reuses its existing
identity.

For custom gateways, the binding remains opt-in and works with another
gateway-specific header name by setting `session_header`. Do not also define
the same header (case-insensitively) under `default_headers`; startup rejects
that ambiguous configuration. Header names and session IDs are validated
before the provider transport is constructed, and the session ID is limited to
256 UTF-8 bytes and cannot contain path separators, NUL, or CR/LF characters.

For the official `https://opencode.ai/zen/go/...` endpoint, session creation
automatically selects `x-opencode-session`; an explicitly configured
conflicting header name or static value is rejected before dispatch. A
structured `MissingSessionID` HTTP 400 is not retried. Since Agenthicc has
already bound its stable conversation ID, that response indicates the header
was not preserved along the provider/proxy path; the diagnostic directs the
operator to check that path rather than add a redundant setting.
After upgrading Agenthicc, restart the process that manages the background
session and resend any input whose receipt says it was not delivered.

#### Reasoning-content replay

OpenAI-compatible reasoning models can return a hidden
`reasoning_content` field alongside an assistant tool call. Console Go and
similar gateways require that exact field to be passed back when the tool
result is followed by another model request. lauren-ai preserves it on the
assistant conversation message and agenthicc carries it through the session
journal, workflow checkpoints, retries, `--continue`, and `--resume`.

The field is intentionally not rendered as assistant text and is not included
in ordinary TUI diagnostics. Do not try to fix this error by increasing
retries: the provider's HTTP 400 is non-transient. Update to a lauren-ai
release with reasoning-content round-trip support, or start a fresh session if
the existing journal was created by a version that already discarded the
field. The `x-opencode-session` header and `reasoning_content` payload solve
different requirements and should both remain configured for OpenCode Go.

`provider = "openai"` selects lauren-ai's OpenAI transport; no Modal SDK is
required. `base_url` can point at any compatible gateway, vLLM server, or
private endpoint. Secret values should use `{ env = "NAME" }` references (or
the provider's `api_key_env`), never TOML literals. `config show` redacts
literal secrets and displays only environment-variable names. `config validate`
checks the selected profile and resolves required environment variables without
printing their values.

`request_options` maps to lauren-ai 1.4's request-scoped options:
`provider` for vendor fields, `extra_body` for compatible JSON body extensions,
`extra_headers` and `extra_query` for per-request additions, plus optional
`timeout_s`, `max_retries`, and `include_raw_response`. `default_headers`,
`default_query`, and `client_options` configure the underlying provider client.
Profile secrets are resolved again when a resumed session starts; workflow
checkpoints store only the profile name and never store resolved credentials.
OpenAI-compatible endpoints may omit token-usage fields; spawned subagents
normalize those unavailable counts so the response remains usable instead of
failing with an `int + NoneType` error.

Environment variables are safer for credentials:

| Provider | Key | Optional shortcuts |
|---|---|---|
| Anthropic | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` |
| OpenAI | `OPENAI_API_KEY` | `OPENAI_MODEL`, `OPENAI_BASE_URL` |
| Ollama | none | `OLLAMA_MODEL`, `OLLAMA_HOST` |
| LiteLLM | provider-specific | `LITELLM_MODEL` |
| ChatGPT plan | none: `agenthicc provider login chatgpt` (see [the guide](chatgpt-plan.md)) | none; no default model, `/model` lists the account's |

Current provider defaults are defined by `PROVIDER_DEFAULT_MODELS`; consult
the code rather than hard-coding them in support material.

## Workflow calls

Set the maximum number of child frames in a foreground workflow stack. The
base frame has depth zero. A value of zero prevents new calls.

```toml
[workflows]
max_stack_depth = 4
```

## Workflow authoring

Set the repair budget for new authoring runs in the workflow settings.

```toml
[workflows.authoring]
max_repair_cycles = 3
```

Use a non-negative integer. Zero ends the run on the first rejected
validation. Resumed runs keep the limit and the usage saved in their
checkpoint. The phase attempt and turn limits are set separately under
`[execution]`.

## Execution

| Key | Default | Meaning |
|---|---:|---|
| `max_parallel_tasks` | 4 | Workflow parallelism; reflected into the kernel's `SystemSettings` |
| `max_agent_turns` | 200 | Agent-loop iteration cap |
| `authoring_max_generation_attempts` | 20 | Maximum complete source-generation attempts for `create_*` authoring |
| `authoring_max_phase_turns` | 20 | Maximum agent sub-turns in one `create_*` phase; phase definitions may request less |
| `max_output_tokens` | 32768 | Completion-token ceiling for one LLM round-trip |
| `timeout_s` | 3600 | Provider request timeout in seconds; applies to the active profile unless overridden |
| `turn_timeout_s` | 0 | Per-turn watchdog in seconds; zero disables it |
| `auto_compact` | true | Enable proactive model-aware conversation compaction |
| `context_windows` | `{}` | Model id → context window under `[memory.context_windows]` |
| `prompt_cache` | true | Enable provider prompt-cache integration where supported |
| `file_cache` | true | Enable freshness-validated workspace file cache |
| `transport_max_retries` | 10 | Transient provider-stream retry count; preserves the latest committed/current conversation prefix |
| `transport_retry_base_delay_s` | 1.0 | Exponential transport-retry base delay; provider `retry_after` hints are honored |
| `transport_retry_max_total_s` | 600 | Wall-clock ceiling of one retry episode, counted from its first failure; the live retry line says `gives up in 8m`. `0` removes the ceiling (the line then says `no time limit`) |
| `llm_sdk_max_retries` | 2 | Provider SDK retry count |
| `irrecoverable_error_max_retries` | 1 | Bounded retries for provider-originated permanent 4xx errors (a rejected key is one) before resumable checkpointing |

The live usable context budget is derived from the resolved model window and
reservations; it is not a second independent `session_memory_max_tokens`
setting in the current configuration model. `max_output_tokens` is one of those
reservations, so raising it shrinks the live window by the same amount.

`max_output_tokens` must be larger than the biggest single tool call a turn can
make. lauren-ai's own default is 4096, which is not enough for a `write_file`
carrying a whole source file: the provider truncates the completion mid-argument,
the partial tool call is discarded, the sub-turn produces nothing at all, and the
calling phase retries with no visible cause. agenthicc therefore defaults to
32768 and passes the value through explicitly. When a response is truncated the
session prints a friendly notice explaining how to split the file: use
`write_file` for the first chunk, `append_file` for subsequent chunks, and then
read the file to verify it.

```toml
[execution]
max_output_tokens = 32768   # raise for a model that supports a larger completion
```

For very large files, prefer a chunked write — `write_file` for the first chunk,
`append_file` for the rest — rather than relying on a high ceiling.

For project workflow definitions and per-phase model overrides, see the
[custom workflows and TOML configuration guide](custom-workflows-and-config.md).

## Subagents

Operator defaults, routing restrictions, and admission ceilings for `spawn_subagents`
live under `[subagents]`:

```toml
[subagents]
default_model = ""          # empty inherits the parent; may name a model or provider profile
default_effort = ""         # empty inherits the parent's provider effort
# default_context = 16000   # worker memory budget in tokens; omitted uses the model's usable window
# allowed_models = ["model-id", "openai/other-model"]
allow_call_overrides = false # expose model/effort tool overrides only when true
# provider_profiles = ["cheap-openai"] # saved [providers.*] a task may run its worker on
max_depth = 1               # default: workers cannot delegate
max_tasks = 64              # finite task-list ceiling at every depth
max_concurrent = 16         # default concurrency and hard ceiling
max_active_pools = 16       # process-wide active-pool ceiling
max_workers = 32            # maximum workers admitted by one pool
                            # (subagents have no turn, tool-call, iteration, token,
                            # time or cost limit)
stop_grace_s = 5.0          # cleanup grace for cancelled workers
collect_wait_max_s = 60.0   # cap for collect_subagent_results(wait=true), at most 3600
spawn_mode = "background"   # background | foreground
isolation = "auto"          # auto | worktree | shared: give each file-changing worker its own git worktree
worktree_bootstrap = true   # prepare those worktrees from .worktreeinclude and the trusted
                            # setup steps of .agenthicc/environment.toml; false = bare checkout
hooks = true                # run the SUBAGENT_HOOKS that trusted extension files register
                            # (start/stop hooks for every worker); false removes them all
# on_clarification = "queue" # backgrounded worker questions: queue | fail;
                            # unset: queue in the TUI, fail when headless/background

# Nesting is opt-in: raise max_depth and add spawn_subagents to a type's
# allowed_tools before workers of that type can delegate.
# [subagents.depth_limits."2"]
# max_tasks = 12
# max_concurrent = 4
#
# [subagents.depth_tiers."2".reviewer]
# allowed_tools = ["read_file", "search_files"]
# allowed_models = ["model-id"]
```

`spawn_mode = "background"` lets a direct terminal turn, or a turn of a
[background session](background-sessions.md#a-background-session-waits-for-its-terminals-and-pools)
that holds open for its pools (`[background] idle_hold_enabled`), continue after
it receives a pool receipt. Foreground mode waits for the aggregate. Workflow
phases and `--headless` runs resolve to foreground. Remove the
superseded Boolean background setting when migrating an older configuration.

A definition's `model`, `effort`, and `context` values take precedence over
these operator defaults, except `model: inherit`, which explicitly selects the
parent model. When per-call overrides are enabled, those values, and a task's own
`model` and `effort`, take precedence over definitions and defaults (a task's
value over the call's). `allowed_models` constrains routed models;
provider-qualified entries are matched against the active provider. Subagents
cannot change the session's provider endpoint, except through a listed `provider_profiles` profile. Context budgets are clamped to
the selected model's window from `[memory.context_windows]`; an unsupported
provider effort is warned about and retried once without that effort option.

`provider_profiles` is the one way a worker can leave the session provider
(SUBAGENT-30). It lists saved `[providers.NAME]` profiles, each of which must
exist; empty, the default, keeps every worker on the session provider and hides
the task's `provider` field. See
[running a worker on another provider](subagents.md#running-a-worker-on-another-provider)
for what that sends, what it asks, and what it never exposes.

`max_depth = 1` preserves today's flat behavior. A pool at depth 1 does not
expose `spawn_subagents` to its workers; if nesting is enabled, the tool is only
added to a worker whose type explicitly permits it, and never at the depth cap.
Each refusal names the current limit and its setting. Per-depth task/concurrency
ceilings inherit independently from the nearest configured depth; the model may
request less concurrency, but requests above the ceiling are clamped and reported.
Task-count and active-pool limits refuse admission before workers are constructed.
Depth tiers may only narrow a type's declared tools and finite model ceiling; a
widening or unknown type is a configuration error. See
[subagent routing and governance](subagents.md#depth-and-fan-out-governance) for
examples and reporting details. See [subagent routing](subagents.md#memory-and-provider-calls)
for the complete precedence rules.

The pool limits bound admission only: worker count and concurrency decide how
many workers may exist and run at once. Once admitted, a worker has no turn,
tool-call, iteration, token, wall-clock or cost limit and runs until it
finishes, fails, or is stopped on purpose. `subagents.max_tool_calls`,
`max_iterations`, `max_total_time_s`, `max_tokens`, `max_budget` and
`on_budget_exceeded` were removed and a configuration that sets one is refused
at load. `stop_grace_s` bounds how long
the pool waits for cancelled-worker cleanup before recording an overrun; zero
requests immediate cancellation. See the
[subagent guide](subagents.md#concurrency-and-failure-semantics) for
partial-result, retry, and reporting behavior.

## Sessions

```toml
[sessions]
agent_messaging = true   # the default
```

`agent_messaging` offers the agent `list_sessions` and `message_session`, which
reach the other running background sessions of the same project. It is on by
default. `message_session` asks first in Safe mode and is withheld in Plan mode, and
a receiving session reads the message as untrusted context; set it to `false` to
remove both tools. They also require background sessions to be enabled
(`[background] enabled`). See [background sessions](background-sessions.md#messages-from-other-sessions).

## Project instructions

```toml
[instructions]
enabled = true     # the default; false sends no instruction file to any agent
max_chars = 24000  # characters read from each file (1000 to 200000)
```

The session's agent, and every subagent it starts, receives the same block of
instruction files at the end of the stable part of its system prompt, in this
order (a later file wins where two disagree):

1. `~/.agenthicc/AGENTS.md`, your own, always read;
2. `AGENTS.md` in the working directory;
3. `CLAUDE.md` in the working directory.

The two project files are read only for a directory you answered "Work in this
directory?" for (`~/.agenthicc/trust.json`; Yes and Yes, in Plan mode both
count). A repository's text reaches every model request, so a directory nobody
vouched for contributes nothing, and the log names the skipped file
(`untrusted`). Headless, background and detached sessions cannot ask: they read
the same stored answer, so answer the dialog once in a directory (or run
`agenthicc` there interactively) before using them there. A project file must
resolve inside the working directory; a link out of it is skipped
(`outside_workspace`), and a `CLAUDE.md` that links to `AGENTS.md` counts once.

A file longer than `max_chars` is cut and ends with `[truncated: N bytes
omitted]`. A missing file is silent. A file that is not UTF-8, is not a regular
file, or cannot be read is skipped with a named reason (`not_utf8`,
`not_a_file`, `unreadable`) in the log, and the session starts anyway. Edits
take effect on the next turn.

The text is guidance, never permission: it cannot grant a tool, a capability, an
approval or a path, and a worker's policy is built from its mode, role and
parent exactly as without it. With prompt caching on, a changed instruction
file changes the system prompt, so the next request writes a new cache entry
once; sibling workers of one role send identical system text up to the task.

## Tools and MCP

Model-requested commands (`run_bash`, `run_command`, `run_python`,
`run_tests`, background terminals and the git tools) never share
agenthicc's stdin, and run with pagers and git prompts disabled. Their
environment is agenthicc's own minus anything that looks like a credential:
provider API keys, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `*_API_KEY`, and
agenthicc's `AGENTHICC_*` controls. `env_passthrough` re-admits named variables.
Output is captured as the first 16 KB and the last 48 KB of each stream, with
the true size reported. `run_python` and `run_tests` use the project's own
interpreter, chosen in this order: `python`, an active `VIRTUAL_ENV`, the
nearest `.venv`, `uv run python` for a uv project, and agenthicc's interpreter
as a last resort.

```toml
[tools]
allowed = ["read_file", "git_*"]
denied = ["delete_file"]
plugins = []
max_live_tool_calls = 5
group_exploratory_calls = true  # presentation-only grouping of marked reads
max_fs_walks = 2                # search/grep/list walks that may run at once

[tools.exec]
env_passthrough = []        # credential-like variables a command may keep, e.g. ["GITHUB_TOKEN"]
python = ""                 # interpreter for run_python/run_tests; empty = auto-detect
max_output_bytes = 67108864 # a stream past this stops the command (output_limit)
max_cpu_seconds = 0         # RLIMIT_CPU per command on POSIX; 0 = no limit
max_memory_mb = 0           # RLIMIT_AS per command on POSIX; 0 = no limit

[[tools.mcp_servers]]
name = "local-tools"
transport = "stdio"
command = ["python", "-m", "my_mcp_server"]
cwd = "."
auto_connect = true
reconnect_attempts = 3
startup_timeout_s = 10
tool_timeout_s = 60
enabled_tools = ["read_file", "list_directory"]
disabled_tools = ["write_file"]

[[tools.mcp_servers]]
name = "remote-search"
transport = "streamable_http"
url = "https://mcp.example.test/mcp"
auto_connect = false

[tools.mcp_servers.env_headers]
Authorization = "MCP_TOKEN"
```

MCP tokens, command arguments, environment values, headers, and URLs support
approved `${ENV_VAR}` references. New stdio entries use an argv array and never
invoke a shell; legacy `url = "python -m my_mcp_server"` strings remain
compatible and are split without `shell=True`. Available transports are
validated by the MCP bridge; remote servers pass the configured network policy
before connecting. Discovered tools are cached in one session-scoped catalog,
filtered deterministically, and shared by normal chat, Plan mode, workflows,
subagents, and headless runs. A list-change notification or `/mcp refresh NAME`
replaces only the affected server's catalog. For the current user-defined
Python tool journey, including which settings are and are not connected to
direct TUI plugin execution, see the
[user-defined tools guide](tools.md).
The internal identity `mcp:<server>:<tool>` is retained for MCP routing;
the provider-facing schema uses a valid equivalent such as
`mcp_database-dev_create_row`.

The MCP client (`lauren-mcp` with the HTTP/SSE and WebSocket transports) is a
base dependency: there is no extra to install, and it is not imported until a
server is configured. In an environment that lacks it, configured servers stay
visible in diagnostics and fail with the cause and the exact command that fixes
it, and `agenthicc mcp doctor` exits non-zero. See
[Connecting MCP servers](mcp.md).

## Optional CloakBrowser integration

CloakBrowser is not a base dependency. Install it only when browser tools are
needed:

```bash
pip install 'agenthicc[cloakbrowser]'
# or, in a uv checkout:
uv sync --extra cloakbrowser
```

The feature is enabled at the configuration layer by default and browser
destinations are liberal by default for local VPS and sandbox use: localhost,
private addresses, arbitrary HTTP(S) hosts, and all ports are allowed. Set
`allow_all_domains = false` and provide an allow-list when a narrower policy
is required. The package import is lazy, so a base installation still reports
a safe `dependency_missing` status instead of failing session startup.

```toml
[tools.cloakbrowser]
enabled = true
transport = "local"             # local or loopback-only cdp
allowed_domains = []
allow_all_domains = true      # localhost, private addresses, all HTTP(S) hosts/ports
headless = true
max_pages = 4
max_actions_per_turn = 20
max_snapshot_chars = 20000
max_screenshot_bytes = 10000000
```

`allowed_domains` accepts the existing bare-host form and HTTP(S) origin
forms, including an optional port:

```toml
allowed_domains = [
  "https://example.com",
  "https://*.example.org:8443",
]
```

A bare host such as `example.com` allows that host and its subdomains on the
configured HTTP(S) ports. A full origin matches its scheme and port exactly;
the leading `*.` form allows subdomains but not the root host. Paths,
credentials, queries, fragments, and an unrestricted `*` are rejected. The
DNS resolution and HTTP(S)-only validation still apply to every destination.
With the default `allow_all_domains = true`, loopback and private-address
checks are intentionally disabled for this local/sandbox deployment profile.

## Optional Playwright integration

Playwright is an alternative browser backend using Microsoft's official
[`playwright-python`](https://github.com/microsoft/playwright-python) package.
Install it only when this backend is selected:

```bash
pip install 'agenthicc[playwright]'
playwright install chromium
# or, in a uv checkout:
uv sync --extra playwright
uv run playwright install chromium
```

When running the checkout from another uv project (for example, a sibling
`python-password-generator` checkout), `uv sync --extra playwright` selects
that project's extras and therefore cannot see agenthicc's extra. Use an
editable requirement for agenthicc instead:

```bash
uv run --no-project --with-editable '../agenthicc[playwright]' playwright install chromium
OPENAI_API_KEY='...' OPENAI_MODEL='...' OPENAI_BASE_URL='...' \
  uv run --no-project --with-editable '../agenthicc[playwright]' agenthicc --continue
```

The same pattern works with the `cloakbrowser` extra by replacing
`playwright` in both commands. The path is resolved relative to the
consumer-project directory.

Select it explicitly; only one browser backend is exposed to the agent session:

```toml
[tools]
browser_backend = "playwright"  # cloakbrowser, playwright, or none

[tools.playwright]
enabled = true
browser_type = "chromium"        # chromium, firefox, or webkit
allowed_domains = []
allow_all_domains = true
headless = true
max_pages = 4
max_actions_per_turn = 20
max_snapshot_chars = 20000
max_screenshot_bytes = 10000000
allow_persistent_profiles = false
```

Playwright supports the same bare-host and exact HTTP(S) origin formats as
CloakBrowser, including wildcard subdomains and explicit ports. The default
`allow_all_domains = true` permits localhost, private addresses, and every
HTTP(S) host and port. Set it to `false` to enforce hostname matching and
private-address protection. The browser executable and profile path are
operator configuration; they are never supplied by the model.

The browser tools remain available without Playwright installed, but return a
structured `dependency_missing` result. Playwright browser binaries are not
downloaded automatically.

CDP uses the fixed loopback endpoint `http://127.0.0.1:9222`; it cannot be
selected by an agent. Persistent profiles are disabled by default. Do not put
license keys in TOML; the configured `license_key_env` names the environment
variable read by the browser adapter.

The wrapper and its browser binary are third-party software with their own
platform support, download, and licensing terms. Install the pinned
`cloakbrowser==0.5.3` package and any required browser runtime only from the
official distribution channels, and use the tools only against sites and
accounts the operator is authorized to access. Static HTTP tools and browser
tools are separate surfaces: enabling this extra does not broaden ordinary
HTTP or shell-tool permissions.

## Memory and storage

```toml
[memory.context_windows]
default = 128000
"model-id" = 200000
```

`[memory.context_windows]` is the only memory table: it maps model IDs to
context-window sizes, with `default` as the fallback for unknown models. Memory
locations are fixed rather than configurable — session journals, project
memory and the project file cache live under `.agenthicc/`, as described in the
[storage reference](../reference/storage.md).

### Resume transcript size

Large sessions do not replay their entire visual transcript synchronously at
startup. Resume first shows the live workspace, then reads a bounded recent
preview from the tail of `conversation.jsonl`:

```toml
[behaviour]
resume_transcript_turns = 20
resume_transcript_max_events = 128
resume_transcript_max_bytes = 131072
resume_transcript_max_event_bytes = 16384
```

`[ui]` holds accessibility and input preferences (AGX-13): `screen_reader`,
`reduced_motion` and `mouse` (`"auto"`, `"on"` or `"off"`); see the
[terminal workspace guide](tui.md#accessibility-and-the-mouse). It also holds
the colour theme and glyph set (TUX-01): `theme` (`"auto"`, `"dark"`,
`"light"`, `"high-contrast"`, `"ansi"` or a custom theme name) and `glyphs`
(`"auto"`, `"unicode"` or `"ascii"`); see
[themes and glyphs](tui.md#themes-and-glyphs). The prompt's frame and the
status line (TUX-02) are set by `composer_frame` (`"rules"`, the default,
which looks like Claude Code's input panel, or `"box"`) and by `[ui.statusline] command`, a command whose output replaces
part of the status line; a project file may set the command only once it is
trusted (`agenthicc trust add <file>`). See
[a user status line](tui.md#a-user-status-line).
`stream_text` (UXR-03, default `true`) shows the assistant's answer as it is
written: finished blocks print to the scrollback while the model is still
writing, the block in progress shows above the status line, and the state
says `Writing`. `false` prints the answer once, when the model ends its
message, for a terminal that cannot afford the redraws; it applies to the
whole session. See [the answer as it is written](tui.md#the-answer-as-it-is-written).
`banner` (TUX-03) sets the start-up header: `"compact"` (the default: three
lines, and the mascot only on the first run on a machine), `"full"` (the mascot
and tagline every time) or `"off"` (nothing before the composer, except a failed
pre-flight notice); see [the start-up header](tui.md#the-start-up-header).
`notify`, `window_title`, `hyperlinks` and `editor_links` (TUX-10) set how the
TUI talks to the terminal: notifications when you are away (`"auto"`, `"osc"`,
`"bell"` or `"off"`), the window title, `OSC 8` links on paths and URLs
(`"auto"`, `"on"` or `"off"`) and the editor those links open in (`"vscode"`,
`"cursor"`, `"idea"` or `"zed"`); see
[terminal integration](tui.md#terminal-integration).
`tool_detail` (TUX-06) sets how
much of each tool call the transcript shows: `"compact"` (the default, one row
per call; failures show their last lines), `"normal"` (plus a four-line preview
of reads and commands) or `"verbose"` (the whole bounded output); `/details`
changes it for the session, see [tool rows](tui.md#tool-rows). `layout` (TUX-09)
is `"inline"` (the default: the conversation goes to the terminal's own
scrollback) or `"fullscreen"` (the session runs in the alternate screen, with a
scrolling transcript pane over the docked composer; `/fullscreen` switches it
for a session, and `screen_reader` forces `inline`); see
[the fullscreen layout](tui.md#fullscreen-layout). Key bindings
live in their own file, `~/.agenthicc/keybindings.toml`
([key bindings](tui.md#key-bindings)).

`[behaviour]` also sets the prompt's height and the redraw cap (AGX-11):

```toml
[behaviour]
composer_max_rows = 12  # prompt rows shown before scrolling (3–200)
frame_interval_ms = 16  # shortest gap between two redraws (0–1000); typing is not delayed
```

`resume_transcript_turns` limits the number of recent complete turns considered.
Setting it to `0` removes only this turn-count limit; the hard page limits still
apply. The defaults cap the preview at 128 events, 128 KiB of serialized event
data, and 16 KiB per decoded event. Configured values are clamped to hard
maximums of 1,024 events, 1 MiB per page, and 128 KiB per event. Older events
remain available on demand with `/history` (the transcript view, which expands
an event to its full stored output with `Enter`). Browsing history never inserts
old events into live scrollback.

The limits affect only the visual preview and the input editor's accepted
user-message history, which are projected from the same page. Provider
conversation memory, the durable journal, usage records, workflow checkpoints,
and the persisted transcript remain complete and unchanged. `/startup` reports
the provider-journal restore, first-frame, preview-read, input-history
projection, preview-render, and interactive-input readiness timings without
including transcript text.

## Security

```toml
[security]
allowed_paths = ["/absolute/path/to/project"]
network_allow_list = ["api.example.com"]
authored_extension_policy = "auto"
```

`WorkspaceView` resolves real paths, so `..` traversal, absolute escapes, and
symlink escapes are rejected. `NetworkGuard` permits exact hosts and
subdomains of an allow-listed domain. An empty network list blocks outbound
hosts when an explicit guard is used. The ordinary project-tool path does not
currently inject these boundaries into user callables automatically.

`authored_extension_policy` controls publication of runner-approved
extensions. The default `auto` publishes the validated set and reloads it
without a trust prompt. `stage_only` keeps the set for operator approval.
A user-global `stage_only` setting takes precedence over project configuration.
An explicit environment or CLI override can change the policy for an invocation.

Security-bypassing flags such as `--dangerously-skip-permissions` are CLI-only
and are intentionally not persisted in TOML.

## Removed settings

Settings that nothing read have been deleted rather than left inert (PRD-250
S-03): the `[api]`, `[hooks]` and `[storage]` sections; `[memory]`'s
`project_memory_path`, `vector_db` and `session_ttl_seconds`;
`execution.max_concurrent_intents`, `execution.agent_pool_size` and
`execution.provider_capabilities`; `behaviour.confirm_exits` and
`behaviour.verbose`; `security.sandbox_mode`, `security.max_tool_cpu_seconds`
and `security.max_tool_memory_mb`; and every `[plugins]` key except
`strict_cli_shadow`. A configuration file that still sets them loads, but the
values have no effect. A test asserts that every remaining settings field has a
reader.

## Adding a setting

1. Add the typed field and default to the relevant settings dataclass.
2. Parse it in `_dict_to_config()` and include env/CLI coercion if appropriate.
3. Define its security and precedence semantics.
4. Add merge, validation, and effective-value tests.
5. Update this table, README examples, `llms-full.txt`, and the changelog.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| An override on the command line does nothing | Precedence is CLI over environment over file, and the key must be `section.key` | Pass `--set execution.model=...` exactly; validate with `agenthicc config validate` |
| A secret ends up in the file | A literal value was used instead of an environment reference | Use `--set-secret section.key=ENV_VAR`; the value is read from the environment, never stored |
| Validation passes but a value is still wrong | Validation checks the schema, not your intent | `config validate` confirms syntax and known keys; `config show` (or `config profiles`) shows what actually resolved |
| The wrong config file is read | A relative path or a different project root | Pass `--config PATH`, and confirm with the `path` field of `agenthicc mcp list --json` |
| A section is ignored | The section name is not one of the recognised ones | Real sections: `execution`, `providers`, `behaviour`, `tools`, `memory.context_windows`, `security`, `plugins`, `skills`, `agents`, `subagents`, `loops`, `background`, `workflows.<name>` |
| A `[behavior]` section has no effect | The real key is spelled `behaviour` with a British `-our` | Rename the section. This is a config key, not prose, so it must stay byte-accurate in every example |
| A profile is not applied | Profiles select a bundle of execution settings | List them with `agenthicc config profiles`, then select one with `[execution] profile` |
| A new config file is needed | None exists or it was moved | `agenthicc config init` creates one; `--force` overwrites, so inspect first |
| Two different `timeout` keys are confusing | `timeout_s` is the LLM timeout while `turn_timeout_s` governs a turn | This naming inversion is real. Set both deliberately, or set neither |

### Validate, then show, then test

Those are three different questions and the order matters:

```bash
PYTHONPATH=src python -m agenthicc config validate
```

```text
Configuration is valid: legacy execution settings (anthropic/deepseek-v4.1-flash)
```

`validate` answers "is this acceptable?". `config show` answers "what resolved?".
Neither answers "does the provider accept it?" — for that, run a real turn and
watch the first request fail or succeed.

### Generated configuration must stay parseable

`WorkflowConfig` and generated workflows read the same snapshot the runner
passed into session construction, so a config that only *looks* right can still
break a generated workflow. Keep generated TOML minimal and validate it, rather
than round-tripping a hand-edited file through several tools.
