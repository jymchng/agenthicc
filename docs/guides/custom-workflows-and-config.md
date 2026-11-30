# Custom workflows and TOML configuration

This guide shows how to define a project workflow and configure its phase
models. The workflow graph is Python; values that vary between projects or
environments belong in `agenthicc.toml`.

| Concern | Configure it in |
|---|---|
| Phase order, transitions, roles, tools, and turn limits | `PhaseSpec` in a Python workflow plugin |
| Workflow-specific values such as phase model IDs | `[workflows.<name>]` in TOML, read by `build_params()` |
| Provider profiles, endpoint, credentials, and request options | `[providers.<name>]` plus `[execution].profile` |

## 1. Create the project layout

Put the workflow and its configuration in the project:

```text
my-project/
├── .agenthicc/
│   ├── agenthicc.toml
│   └── workflows/
│       └── release_review/
│           ├── runner.py       # required entry point
│           └── ...             # optional: the modules and subpackages runner.py imports
└── ...
```

Only `runner.py` is required. The directory is loaded as one package, so
`runner.py` can import sibling modules and subpackages with relative imports,
and each of them is validated and trusted with it. A workflow with its own
runner puts each phase in a module of its own; see
[Lay out a custom runner](#lay-out-a-custom-runner-one-module-per-phase).

Workflows can also be installed globally in `~/.agenthicc/workflows/`. The
discovery order is built-ins, user-global plugins, then project-local plugins;
a later workflow with the same `name` replaces an earlier one. Files whose
names start with `_` are ignored. See the [workflow guide](workflows.md) for
the complete discovery and trust model.

## 2. Define the workflow phases

The default runner uses `PhaseSpec` to execute a phase graph. This example has
three phases and gives each phase a stable name that can be used by its model
configuration:

```python
"""Project-local release review workflow."""

from collections.abc import Mapping
from dataclasses import dataclass

from agenthicc.workflows.plugin import PhaseSpec, WorkflowParams, WorkflowPlugin


@dataclass
class ReleaseReviewParams(WorkflowParams):
    plan_model: str = ""
    execute_model: str = ""
    verify_model: str = ""

    def get_phase_models(self) -> dict[str, str]:
        return {
            "plan": self.plan_model,
            "execute": self.execute_model,
            "verify": self.verify_model,
        }


def _string(source: Mapping[str, object], key: str) -> str:
    value = source.get(key, "")
    return value.strip() if isinstance(value, str) else ""


class ReleaseReview(WorkflowPlugin):
    name = "release_review"
    description = "Plan a release, implement the work, and verify the result."
    mode_bindings = ["Yolo", "Plan"]
    phases = [
        PhaseSpec(name="plan", agent_type="planner", max_turns=12, next="execute"),
        PhaseSpec(name="execute", agent_type="executor", max_turns=40, next="verify"),
        PhaseSpec(name="verify", agent_type="reviewer", max_turns=16),
    ]

    @classmethod
    def build_params(cls, source: Mapping[str, object]) -> WorkflowParams:
        return ReleaseReviewParams(
            plan_model=_string(source, "plan_model"),
            execute_model=_string(source, "execute_model"),
            verify_model=_string(source, "verify_model"),
        )
```

`build_params()` receives the merged `[workflows.release_review]` table.
The `WorkflowParams.model_for_phase()` method uses a configured model when
its value is non-empty and otherwise falls back to `[execution].model`.

The default `WorkflowPlugin.build_runner()` is sufficient for this example.
Use a custom `build_runner()` only when the workflow needs execution logic
that the generic phase runner does not provide. A custom parameter is only
useful if the selected runner reads it; adding an arbitrary TOML key does not
change runtime behaviour by itself.

### Phase prompt semantics

For this inherited generic runner, `system_prompt_override` is the phase's
role-prompt override:

```python
PhaseSpec(
    name="verify",
    agent_type="reviewer",
    system_prompt_override=(
        "You are in VERIFY. Inspect the artifact, run the checks, and call "
        "approve_review(summary) or reject_review(reason)."
    ),
)
```

The non-empty override replaces the `AgentsRegistry` prompt for the selected
role. The runtime still adds the global/base system prompt, requirements
clarification policy, transition-tool instructions, capability filtering, and
the current phase context. With the prompt-cache contract enabled, the phase
override is dynamic context rather than part of the stable system prefix.

If you implement `build_runner()` and write phase functions yourself, the
phase function is the prompt owner instead:

```python
await self.run_phase(
    intent=context.intent,
    text=phase_context,
    system_prompt="You are in VERIFY. Check the generated artifact.",
    stable_system_prompt=CACHE_CONTRACT,
    shared_memory=context.shared_memory,
    tools=phase_tools,
)
```

`run_phase(system_prompt=...)` does not automatically consult
`PhaseSpec.system_prompt_override`; the explicit argument wins. This prevents
metadata from silently overriding a specialized state machine. If the custom
runner wants one source of truth, it must explicitly read the spec and pass its
override into `run_phase()`. Keep phase state, artifacts, questions, answers,
and summaries in `text`/dynamic context, not in `CACHE_CONTRACT`.

### Lay out a custom runner: one module per phase

When the workflow ships its own runner, keep `runner.py` as the entry point and
give each phase a module. This is the layout `create_workflow` writes and its
`show_workflow_template()` tool returns:

```text
release_review/
├── runner.py          # plugin class, PhaseSpecs, runner class with run(),
│                      # resume() and the dispatch loop only
├── state.py           # state enum, context dataclass, checkpoint codec
├── contract.py        # CACHE_CONTRACT and other stable text
├── phases/
│   ├── __init__.py    # a docstring; validation rejects an empty Python file
│   ├── plan.py        # PROMPT, make_tools(event, data), run(runner, ctx, memory)
│   ├── execute.py
│   └── verify.py      # the same, plus an optional gate(runner, ctx)
└── checks/            # workflow-specific logic, in as many modules as it needs
```

Each phase module exports `PROMPT`, `make_tools(event, data)` for its
transition tools, `run(runner, ctx, memory)` for the phase itself, and
optionally `gate(runner, ctx)` for a check the runner owns. The runner's method
for a state only delegates, and the `PhaseSpec` declares the module's prompt, so
there is one source of truth for it:

```python
# runner.py
from .phases import plan, verify

class ReleaseReviewRunner(CodePlanRunner):
    async def _verify(self, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
        return await verify.run(self, ctx, memory)

class ReleaseReview(WorkflowPlugin):
    phases = [
        PhaseSpec(name="plan", next="verify", system_prompt_override=plan.PROMPT),
        PhaseSpec(name="verify", system_prompt_override=verify.PROMPT),
    ]
```

```python
# phases/verify.py
from ..contract import CACHE_CONTRACT
from ..state import ReleaseContext, ReleaseState

PROMPT = "You are in VERIFY. Run the checks, then call release_passed(summary)."

async def run(runner: CodePlanRunner, ctx: ReleaseContext, memory: ShortTermMemory) -> ReleaseState:
    ...  # call runner.run_phase(..., system_prompt=PROMPT), check the event, return the next state
```

A phase module takes the runner as an argument and imports `state.py` and
`contract.py`, never `runner.py`, so the package has no import cycle.

The layout is advice. Validation in `create_workflow` reports a phase without a
module, phase prompts, transition-tool factories or gates left in `runner.py`,
`runner.py` over 600 lines and any file over 800, always as warnings and never
as errors; a workflow that keeps everything in `runner.py` still loads, runs and
publishes. See the workflow guide's
[layout warnings](workflows.md#layout-warnings).

## 3. Configure the workflow in TOML

Create `.agenthicc/agenthicc.toml`:

```toml
[execution]
provider = "anthropic"
model = "claude-sonnet-4-5"
max_agent_turns = 200

[workflows.release_review]
# Empty means: use [execution].model for that phase.
plan_model = "claude-sonnet-4-5"
execute_model = "claude-haiku-4-5"
verify_model = "claude-sonnet-4-5"
```

This lets the inexpensive execution phase use a different model while the
planning and verification phases use the session model. Keep API keys and
tokens in the provider environment instead:

```bash
export ANTHROPIC_API_KEY="..."
```

The built-in `code_plan` workflow uses the same mechanism:

```toml
[workflows.code_plan]
plan_model = ""
execute_model = "claude-haiku-4-5"
review_model = "claude-sonnet-4-5"
summary_model = ""
```

Its accepted parameter names are `plan_model`, `execute_model`,
`review_model`, and `summary_model`. Custom workflows choose their own
names and map them to phase names in `get_phase_models()`.

`goal_flow` accepts optional resource limits for its dynamic goal list:

```toml
[workflows.goal_flow]
max_goals = 1000
max_goal_text_chars = 4096
```

The limits reject a mutation that would exceed the configured resource
budget; they never truncate text or silently clamp an insertion index. Goal
list state itself is checkpointed by the workflow runner, so changing these
values affects future mutations and does not rewrite an existing checkpoint.

`max_phase_attempts` (default 5, at most 20) is how many times `goal_flow`
retries a phase whose agent answered without running a tool or calling the
phase's transition tool. See
[How `goal_flow` spends its attempts](workflows.md#how-goal_flow-spends-its-attempts).

## Use `create_workflow` to author this shape

The built-in authoring workflow can generate the Python side of this design
from a natural-language request:

```text
/workflow call create_workflow Create a release workflow with plan, execute, and verify phases. Make the execute model configurable through TOML.
```

The read-only design phase records the workflow's name and phase graph.
Before generation, the runner derives the canonical target
`.agenthicc/workflows/<name>/` from the authorized project workspace. It creates
a run-owned pending marker there before exposing package-scoped writer tools;
`runner.py` and optional workflow-local helpers are authored directly at that
target, and a deterministic manifest records their relative paths, sizes, line
counts, and hashes. The agent cannot choose a different destination. Normal
workflow discovery skips a pending package before trust checks or imports, so
partial source cannot become runnable accidentally.

The same tools revise the package in place. `list_files()` shows what is on
disk, `replace_in_file(path, old, new)` changes exact text inside a file, and
`delete_file(path)` removes a module that is no longer needed (never
`runner.py`). `validate_workflow_cache_contract()` runs the deterministic
package check before the agent hands over. The
[workflow guide](workflows.md#generation-writes-directly-to-the-canonical-package-under-a-pending-marker)
lists every generation tool.

An authored update must match the installed digest. Replacing an unrecorded
workflow requires explicit approval. The runner backs up the original package
and trust records before changing the target. After validation and summary,
the session publishes the approved package and reloads the registry. With
`stage_only`, the package remains pending until `/authored approve <run-id>`
or `/authored reject <run-id>`.

Resume interruptions with `/workflow resume <run-id>`. To discard the
candidate, use `/workflow return --abandon` for a called workflow or
`/workflow reset <run-id>` for a saved run. These commands restore any original
bytes and trust records after checking that the run still owns the transaction.

A generated plugin declares `WorkflowInvocation` with a `when_to_use`
description of at most 200 characters and a `returns` description. It opts in
to agent entry when the request calls for it and declares any required human
gate. Its typed `build_params` accepts default settings and rejects unknown
keys.

The authoring runner also gives the agent a live, bounded, redacted snapshot of
the effective tool catalog, phase capabilities, mode filtering, workspace and
cache contracts, and browser/MCP availability. The snapshot is fingerprinted
for checkpoint provenance; secrets, headers, prompt contents, and tool
arguments are not included. The inspection tools
`describe_authoring_session()` and `explain_authoring_tool_access(name)` expose
the same snapshot and its availability decisions.

The validate phase first imports and checks the exact pending package through
its explicit candidate-validation boundary, then runs a bounded fake-provider
smoke contract. For a custom runner this checks event-backed transitions,
prose-only non-transition, checkpoint JSON round-tripping with memory
reattachment, resume at the saved state, and error propagation without
network/browser/MCP calls. Normal registry checks remain unchanged and continue
to exclude the package until finalization.

Every generated custom runner must use the cache-stable `CACHE_CONTRACT`, pass
it as `stable_system_prompt` to `CodePlanRunner.run_phase()`, keep phase state
and artifacts dynamic, use the parent session's `conversation_id`, memory,
workspace policy, and browser/MCP tools, and ask the user focused questions for
material ambiguity instead of guessing. It must provide JSON-compatible
checkpoint codecs; checkpoint contexts have no framework-imposed serialized
byte ceiling. The framework still validates JSON shape and rejects unsupported
runtime objects, and the filesystem remains the practical capacity boundary.
It must re-raise ordinary errors to the framework failure finalizer. A
simple unconditional graph may use the inherited generic runner. The generated
TOML is a template for you to copy into `.agenthicc/agenthicc.toml`; the
authoring workflow does not silently modify configuration files or write
secrets.

When a generated workflow is used as a downstream stage of `reconstruct_site`,
it should treat the reconstruct evidence manifest as an external artifact
reference: carry its path, revision, and content hashes in typed context, and
rehydrate/verify them before use. Keep those references in the dynamic phase
context, not in `CACHE_CONTRACT` or a stable tool schema. This preserves the
same prompt-cache epoch and lets the generated workflow resume with the
session's existing conversation and memory without duplicating research bodies.

### Optional integration declarations

If a generated plugin uses an optional service, declare its dependency on the
plugin rather than relying on a prompt convention:

```python
required_integrations = ("playwright",)       # validation warns if unavailable
optional_integrations = ("mcp",)             # unavailable is reported as degraded
integration_fallbacks = {"playwright": "text-only report"}
```

Use `cloakbrowser`, `playwright`, `mcp`, or `mcp:<server>` as names. The
validation report records safe integration states without URLs, headers, or
credentials. A missing required integration must have a declared, usable
fallback or the package is rejected with installation/configuration guidance.

## 4. Choose a provider

Provider selection is session-wide and profile-aware:

```toml
[execution]
profile = "modal_kimi"

[providers.modal_kimi]
provider = "openai" # native or OpenAI-compatible endpoint
model = "your-default-model"
base_url = "https://your-endpoint.modal.run/v1"
api_key_env = "MODAL_API_KEY"

[providers.modal_kimi.request_options.provider]
reasoning_effort = "none"
```

The profile is resolved once when a session starts and is inherited by every
phase, including generated custom workflows and subagents. A resumed workflow
stores only the profile name; the current environment is consulted again for
rotated secrets. `provider = "openai"` is the OpenAI-compatible adapter and
does not require a Modal-specific SDK.

Per-phase model selection is supported, but per-phase provider/profile selection
is not. A setting such as
`[workflows.release_review.phases.plan].provider` is not consumed by the
current runner. The session creates one provider transport and phase overrides
replace its model only; the profile's endpoint, headers, request options, and
credentials remain session-wide.

If phases must use different provider backends, use one of these patterns:

1. Run separate workflow invocations with different `[execution].profile` settings.
2. Put a LiteLLM gateway behind `provider = "litellm"` and use the routed
   model IDs exposed by that gateway in the phase model fields.
3. Keep one provider for the workflow and vary only the model per phase.

## 5. Run and reload the workflow

Check discovery before running it:

```bash
uv run agenthicc workflows list --json
```

Run it headlessly:

```bash
uv run agenthicc workflows run release_review \
  --intent "Prepare the release and verify the tests" \
  --json
```

In the TUI, select it with:

```text
/workflow release_review
```

After editing a plugin file, reload the registry in the active session:

```text
/workflow reload
```

`/workflow reload` rescans Python workflow files and packages. Restart
the session to apply changes to the TOML configuration.

You can keep a separate configuration file for a workflow or environment and
select it explicitly:

```toml
# .agenthicc/release.toml
extends = "agenthicc.toml"

[workflows.release_review]
plan_model = "claude-sonnet-4-5"
execute_model = "claude-haiku-4-5"
verify_model = "claude-sonnet-4-5"
```

```bash
uv run agenthicc --config .agenthicc/release.toml \
  workflows run release_review --intent "Prepare the release" --json
```

The same `--config` option selects the file for a TUI session. `extends` is
resolved relative to the file that declares it, so this pattern can share the
base project configuration without duplicating provider credentials.

## Configuration precedence and current limitations

Configuration is merged in this order, from lowest to highest priority:

1. Built-in defaults.
2. The first discovered user configuration under `~/.agenthicc/`.
3. The first discovered project configuration under `.agenthicc/`.
4. Environment overrides and provider shortcuts such as `OPENAI_MODEL`.
5. CLI `--set` overrides for supported configuration fields.

Tables are deep-merged; a higher-priority scalar or list replaces the lower
value. `extends = "..."` can share a base TOML file. For workflow-specific
parameters, use the TOML table shown above: the current generic environment
and `--set` parsers address top-level sections and do not reliably address
nested `[workflows.<name>]` keys.

| Requirement | Supported path |
|---|---|
| Define a workflow and its phase graph | Python `WorkflowPlugin` + `PhaseSpec` |
| Assign a phase role and capabilities | `PhaseSpec.agent_type` and capability fields |
| Assign a different model to each phase | `WorkflowParams` subclass + `[workflows.<name>]` |
| Select the provider | `[execution].provider` for the whole session |
| Select a different provider per phase | Not currently supported by the default runner |
| Change a phase's static turn limit | `PhaseSpec.max_turns` |
| Add custom runtime settings | Typed params plus a custom runner that consumes them |

For transitions, retries, parallel phases, resume state, and generic-runner
caveats, see [Workflows](workflows.md). For provider credentials,
configuration-file discovery, and security settings, see
[Configuration](configuration.md).

## Try it

The workflow registry is the part of this guide most worth verifying from a
shell, because the documentation's own table has historically under-reported
it:

```bash
PYTHONPATH=src python -m agenthicc workflows list
```

```text
code_plan [builtin] — Plan → Execute → Review → Summary  (single agent, shared memory)
  phases: plan → execute → review → summarize
  modes: Plan
copy_website [builtin] — Study a website with Playwright, then rebuild it with Next.js, ...
  phases: extract_target → site_study → design_spec → scaffold → implement_layout → ...
  modes: manual
create_workflow [builtin] — Design → Generate → Validate → Summary  (author a new custom workflow)
  phases: design → generate → validate → summarize
  modes: manual
goal_flow [builtin] — Clarify intent into goals, implement and verify each goal, then summarize.
  phases: clarify → decide_goals → implement_goal → verify_goal → summarize
  modes: manual
```

The listing is authoritative: eight builtins are declared in the lazy builtin
table, and each entry prints its phase chain and its modes. Note that
`copy_website`'s `modes: manual` means it is not offered by the automatic mode
cycle — it is an explicit choice.

Custom configuration is validated the same way as any other:

```bash
PYTHONPATH=src python -m agenthicc config validate
```

```text
Configuration is valid: legacy execution settings (anthropic/deepseek-v4.1-flash)
```

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| A custom workflow is not in `workflows list` | It is not registered in the builtin table or plugin discovery | Verify the registered name, then run a normal session so project discovery runs |
| A workflow runs but every phase is skipped | The phase chain declares no transitions to reach them | Give each `PhaseSpec` an explicit transition; the runner follows declarations, not prose |
| A generated workflow fails to import | An optional import at module scope | Keep optional imports inside a phase or tool factory, and declare a readiness dependency |
| A workflow phase advanced after a failed command | `require_successful_commands` was not set | Set it on the `PhaseSpec`; failed, timed-out, cancelled, rejected, and orphaned outcomes then stop the phase before its `next` transition |
| A preview service phase ends immediately | The wait policy defaulted to foreground | Use `terminal_wait_policy="background"` with `command_lifecycle="service"` |
| A `PhaseSpec` raises at construction | `__post_init__` validation rejects inconsistent fields | Read the message; the validation traps are deliberate and catch contradictory declarations |
| An override in `[workflows.<name>]` is ignored | The section name must match the registered workflow name | Check `workflows list` for the exact name, then match it in TOML |
| A resumed run repeats work | Checkpoint topology was not resolved | Use the checkpoint codecs and `resolve_checkpoint_topology` rather than assuming a linear chain |
| Prompt caching behaves inconsistently | The cache contract was broken by reordering the stable prefix | The stable system policy plus deterministic stable-tool schemas form the reusable prefix; dynamic context is appended after it |
| A workflow name is ambiguous with an alias | Aliases resolve at the registry boundary | `code_plan` also answers to `Plan`; prefer the canonical name in configuration |

### Eight builtins, and the README says five

`code_plan` (alias `Plan`), `copy_website`, `create_workflow`, `goal_flow`,
`create_tools`, `make_book`, `reconstruct_site`, `site_imitate`. Do not
quote a five-row table; run `workflows list`.

### Phase declarations are the contract

A `WorkflowPlugin` exposes phase specifications and a runner; the runner
consumes *structured outcomes*, never human-readable output. If a workflow
"works" but does not advance, the transitions are wrong. If it advances when it
should not, a requirement flag is missing.
