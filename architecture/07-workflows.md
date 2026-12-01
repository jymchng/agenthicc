# 07 — Workflows

A workflow is a named graph of phases. Each phase is one or more agent turns
with its own role, tool ceiling and exit condition. Workflows are optional: a
session with no workflow selected runs direct agent turns.

`workflows/` is the largest package (about 42,000 lines), but most of that is
the built-in workflows themselves. The engine is small.

## The engine

| Module | Contents |
|---|---|
| `workflows/plugin.py` | `PhaseSpec`, `WorkflowPlugin`, `WorkflowContext`, `PhaseRole`, `WorkflowInvocation` |
| `workflows/config.py` | `WorkflowConfig`: what the session hands a runner |
| `workflows/registry.py` | `WorkflowRegistry`: stores plugin classes with their provenance |
| `workflows/loader.py` | Discovery of `<name>.py` files and directory packages with a `runner.py` |
| `workflows/default/runner.py` | `WorkflowRunner`: the generic runner for declarative phase graphs |
| `workflows/phase_lifecycle.py` | The ordering-sensitive calls every runner makes: phase publication, boundary checkpoints, resume |
| `workflows/checkpoint.py` | Serializable checkpoints and context codecs |
| `workflows/stack_tools.py` | Model-facing workflow inventory, status and deferred call requests (`enter_workflow`) |
| `workflows/authoring/` | Shared rules for staging, validating and repairing authored extensions |

### `PhaseSpec`

| Field | Meaning |
|---|---|
| `name` | Phase name |
| `agent_type` | The role that runs it (`auto` by default); the role prompt comes from `AgentsRegistry` |
| `system_prompt_override` | Replaces the role prompt when non-empty |
| `mode_override` | A mode for this phase |
| `allowed_capabilities` | The phase's capability ceiling, intersected with the session mode's blocked capabilities |
| `max_turns` | Turn limit for the phase |
| `output_schema` | Optional structured output |
| `next`, `on_reject`, `on_error` | Edges of the graph |
| `terminal_wait_policy` | `foreground` or `background` for commands the phase runs |

### `WorkflowPlugin`

A class with `name`, `description`, `phases`, `mode_bindings`, `invocation` and
`required_startup_phases`, plus classmethods the engine calls:
`build_runner(config, mode_manager)`, `build_params(source)`,
`create_initial_context(...)`, and the checkpoint codec pair
`checkpoint_context_to_payload` / `checkpoint_context_from_payload`.

The plugin owns runner construction. The session never branches on a workflow's
name.

## Two kinds of runner

- **Declarative.** A plugin that only declares `phases` is run by
  `WorkflowRunner` (`workflows/default/runner.py`), which walks the graph.
- **Custom state machine.** A plugin whose `build_runner` returns its own runner
  (`code_plan`, `create_workflow`, `goal_flow`, `ui_ux_pro_max`, …) implements
  its phases as methods. Its explicit `system_prompt` argument is the source of
  truth; it must opt into any `PhaseSpec` prompt it wants.

Both run each phase turn through `run_phase_turn`
(`runners/workflow_phase_subagents.py`) and `_run_agent_turn`, so a phase turn
is an ordinary agent turn with a phase's tools and policy.

## Built-in workflows

Built-ins are declared as descriptors in `workflows/registry.py` and loaded
lazily, so listing workflows does not import them.

| Name | Package | Purpose |
|---|---|---|
| `code_plan` | `workflows/code_plan/` | Plan, review, execute |
| `parallel_code_plan` | `workflows/parallel_code_plan/` | The same with parallel workers in git worktrees |
| `goal_flow` | `workflows/goal_flow/` | Clarify intent into goals, implement and verify each, summarize |
| `create_workflow` | `workflows/create_workflow/` | Author a new workflow, validate it in a sandbox, publish it |
| `create_tools`, `create_skills` | `workflows/create_tools/`, `workflows/create_skills/` | Author tools and skills into a staging directory |
| `ui_ux_pro_max` | `workflows/ui_ux_pro_max/` | Design-intelligence and implementation specialists |
| `mobile_friendly` | `workflows/mobile_friendly/` | Evidence-led mobile audit and enhancement; an `audit_only` topology skips approval and implementation |
| `reconstruct_site`, `site_imitate`, `copy_website` | their packages | Study a site in a browser and rebuild it |
| `make_book` | `workflows/make_book/` | Write and compile a book |

## The workflow stack

Workflows nest. A workflow can call another (`enter_workflow`), and the child's
result returns to the parent.

```mermaid
flowchart TD
    U["User turn"] --> TS["TUISession.run_turn"]
    TS --> ST["WorkflowStack (runners/workflow_stack.py)"]
    ST -->|"frame selected"| PL["WorkflowPlugin.build_runner"]
    PL --> RN["runner"]
    RN --> PH["phase turn -> _run_agent_turn"]
    PH -->|"enter_workflow"| PUSH["push child frame"]
    PUSH --> PL
    RN -->|"finished"| RET["return packet -> parent frame's next turn"]
    RN --> H["WorkflowRunHandle"]
    H --> CK["WorkflowCheckpointStore"]
    ST --> K["kernel: workflow_frame_* events"]
```

| Piece | Module | Owns |
|---|---|---|
| `WorkflowStack` | `runners/workflow_stack.py` | The pure call stack and returns; no I/O |
| `WorkflowRunHandle` | `runners/workflow_handle.py` | One run's lifecycle: phase, pause, resume |
| `WorkflowCheckpointStore` | `runners/workflow_checkpoint_store.py` | `checkpoint.json`, `return.json`, `.claim` per run |
| `WorkflowRecoveryCoordinator` | `runners/workflow_recovery.py` | Which records are recoverable; fail-closed |
| Kernel frame records | `kernel/state.py` (`WorkflowFrameRecord`) | The durable, auditable view of the stack |

A turn started by a runtime wake (a subagent or terminal notice) always runs as
a direct turn, whatever workflow is selected.

## Recovery

A phase writes a checkpoint on entry and at boundaries. After a crash, the
recovery coordinator decides whether a checkpoint is recoverable (the same
topology, a provider profile that still exists, a workspace that matches) and
turns it into one session-bound handle. A run's `.claim` file stops two
processes resuming the same run. `nox -s workflow_recovery` is the CI gate for
checkpoint compatibility, and it resumes every built-in workflow from a
checkpoint that run wrote.

What a resume brings back:

| | What |
|---|---|
| Restored | The typed context, the phase cursor, the conversation (from the journal), results of completed tool calls, and the counters a phase recorded in `phase_progress` |
| Restarted | The current phase's turn, and any counter a runner keeps in a local variable |
| Not restored | Background terminals, subagent pools that were running, live browser pages, and a turn a runtime notice started |

Work in the last row is never silently dropped or silently repeated. An
orphaned terminal and an interrupted pool are each announced once to the
resumed turn through the notice path ([08](08-subagents-and-worktrees.md),
[11](11-background-sessions-and-terminals.md)); the agent may stop
a live orphan whose process identity still matches, and decides whether to
spawn a pool's unfinished tasks again. A phase that owned an interrupted pool
cannot transition until it has collected it.

A checkpoint write that fails while a run pauses is retried once. If it still
fails, the handle goes back to the newest checkpoint on disk and the run stays
`paused`, with a diagnostic naming the phase and time a resume continues from.
Only a run with no checkpoint at all becomes `failed`.

## Links

- `workflows` imports `tools`, `plugins`, `runners`, `worktrees`, `skills`,
  `background`, `kernel` and `agent_tools` at module level; the TUI, agents,
  memory, config, subagents and commands lazily.
- Imported by `runners`, `plugins` and `subagents` at module level.
- User-defined workflows: `~/.agenthicc/workflows/` and `.agenthicc/workflows/`
  ([13](13-extension-points.md)).
- Guides: `docs/guides/workflows.md`, `docs/guides/custom-workflows-and-config.md`,
  `docs/reference/code-plan.md`.
