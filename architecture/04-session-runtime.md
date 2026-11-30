# 04 — Session runtime (`runners`)

`runners` is where a session is assembled and driven. It has no package
docstring because it is not one idea: it is the set of modules that connect
every other component for the length of a session.

## `SessionContext`: the session's singletons

`runners/session_context.py` defines one dataclass that holds everything
session-scoped. A runner receives it; nothing is a process global.

| Group | Fields |
|---|---|
| State | `processor` (kernel), `app_state` (TUI reactive state), `session_log` |
| Interaction | `approval_svc`, `mode_manager`, `command_bus`, `console` |
| Registries | `workflow_registry`, `agents_registry`, `subagent_registry`, `cmd_registry`, `trigger_registry` |
| Model | `agent_runner` (lauren-ai), `session_conversation`, `model_label`, `effort`, `usage_ledger` |
| Tools | `mcp_registry`, `mcp_manager`, `terminal_manager`, `browser_manager`, `mention_cache` |
| Memory | `memory_router`, `semantic_index` |
| Configuration | `cfg`, `config_path`, `session_id` |
| Extensions | `reload` (a `ReloadService`, built in `__post_init__`) |
| Recovery | `pending_resume`, `workflow_stack` (derived), `session_service` |

## Building a session

Construction is ordered so that nothing durable is opened before the session is
exclusively owned, and nothing slow runs before the first frame.

1. **Owner lease.** `runners/session_lease.py` claims the session
   (`<session>/.owner`) before journals, providers, tools or the transcript are
   opened. A workflow-run claim is a separate, nested guard.
2. **Startup phases.** `runners/startup.py` tracks named phases with readiness
   gates: `owner_lease`, `session_index`, `session_context`,
   `workspace_policy`, `provider`, `workflow_registry`, `session_service`,
   `semantic_index`, `tui_shell`, and the background ones (`mcp`, `extensions`,
   `browser`, `preflight`, `provider_journal_restore`). A turn that needs a
   phase waits for it with `startup.wait_for(...)`. The module imports neither
   the TUI nor a provider, so headless runs and tests use it too.
3. **Pre-flight.** `runners/preflight.py` answers one question before a turn is
   attempted: can it succeed (is there a credential, is the model known)? The credential
   question is `credential_state`, one function that `/model`, `provider status`, the model
   catalog, subagent provider routes and detached launches ask too: an environment variable, a
   configured key, or, for `chatgpt` (PRD-268), the local sign-in record only. The same module
   owns the background-use consent check (`chatgpt_background_refusal`) that detached launches,
   schedules, `/loop` and `--headless` call.
4. **Provider conversation.** `runners/session_conversation.py` opens the
   journal with the session but folds it into provider memory only on first
   use, or ahead of time on a worker thread.

## The two runners

| | `TUISession` (`runners/tui_session.py`) | Headless (`runners/headless.py`) |
|---|---|---|
| Input | Key events through the command bus | Lines on stdin, or one workflow intent |
| Output | The reactive workspace | Kernel events as JSON lines |
| Turn routing | `run_turn`: workflow runner or direct turn | `execute_workflow` / `_run_headless_agent_turn` |
| Queued input | A FIFO delivered at tool boundaries or between turns | One request at a time |
| Notices | Bound for the turn; an idle session is woken | Delivered at the start of the next run |
| Approvals | An overlay answered by the user | `_HeadlessApprovalService`, a policy answer |
| Shutdown | Closes what the session owns | `_close_headless_session`: processor, index, log, memory, MCP, browser, terminals, service |

`TUISession` is the largest module in the repository (about 8,000 lines). It is
the bridge between the kernel, the workflow stack and the reactive TUI, and it
owns the scheduling of everything that can start a turn: user input, a workflow
return, a subagent or terminal notice, a recurring `/loop` prompt.

## Other modules in `runners`

| Module | Role |
|---|---|
| `agent_turn.py`, `agent_turn_context.py` | One agent turn ([05](05-agent-turn.md)) |
| `workflow_stack.py` | Pure call stack of workflow frames and their returns |
| `workflow_handle.py` | The session-owned lifecycle handle of one workflow run |
| `workflow_checkpoint_store.py` | Atomic checkpoint files |
| `workflow_recovery.py` | Which checkpoints are recoverable, and how one becomes a handle |
| `workflow_phase_subagents.py` | Keeps a phase's subagent continuation inside the workflow's turn |
| `workflow_profile.py`, `model_switch.py`, `model_catalog.py` | Provider profile and model selection |
| `reload.py` | Discovers and publishes extension surfaces: skills, tools, workflows, commands |
| `session_tools.py` | The tools bound to one session for every turn |
| `prompt_contract.py` | Cache-stable prompt and tool composition for workflow turns |
| `retry.py`, `failure_kinds.py` | Transport retry and the user-facing copy for each failure kind |
| `usage_ledger.py` | Session-scoped provider usage accounting |
| `loop_scheduler.py` | Recurring prompts (`/loop`) |
| `process_lease.py`, `session_lease.py` | Crash-recoverable file ownership |
| `durable_ledger.py`, `run_coordinator.py` | Idempotent replay of an interrupted turn |
| `hosted_session.py`, `hosted_view.py`, `hosted_transport.py` | Hosted interactive runtime ([11](11-background-sessions-and-terminals.md)) |
| `authored.py` | Publishes runner-approved authored artifacts |
| `first_run.py`, `startup.py`, `preflight.py` | What happens before the first prompt |

## Links

`runners` imports nearly every other package, at module level or lazily. That is
its job. The reverse direction is the one to watch: `tools`, `memory`,
`subagents`, `workflows` and `background` each import a little of `runners`
(leases, the turn context, the workflow handle). Those are the cycles listed in
[16-dependency-map.md](16-dependency-map.md); most are broken by importing
inside a function.
