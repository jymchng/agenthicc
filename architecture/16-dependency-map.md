# 16 — Dependency map

This is the measured import graph between the packages of `src/agenthicc`, as of
2026-11-29. It is produced by the script at the end of this file, not written by
hand. Regenerate it after a change that moves code between packages.

## How to read it

- **Imports at module level**: importing the package loads these. This is the
  hard dependency.
- **Imports lazily only**: imported inside a function or under
  `TYPE_CHECKING`. The package works without loading these until that code
  runs. Lazy imports are how the first prompt stays fast and how most cycles are
  broken.
- A top-level module such as `config.py` counts as a package of one file.

## The graph

| Package | Imports at module level | Imported at module level by | Imports lazily only |
|---|---|---|---|
| `__main__` | — | — | `cli`, `runners`, `runs` |
| `ads` | — | — | `auth`, `kernel`, `tools` |
| `agent_tools` | `plugins`, `tools` | `workflows` | — |
| `agents` | `effort`, `result_contracts`, `tools` | `tui` | `config`, `plugins`, `runners`, `skills`, `subagents`, `workflows` |
| `auth` | — | — | `tools` |
| `background` | `cli`, `reactive`, `runners`, `tools`, `tui` | `cli`, `runners`, `runs`, `schedules`, `tui`, `workflows`, `worktrees` | `agents`, `commands`, `config`, `effort`, `kernel`, `memory`, `runs`, `subagents`, `workflows` |
| `cli` | `background`, `config`, `plugins`, `project_bootstrap`, `runners`, `runs`, `schedules`, `session_service`, `worktrees` | `background`, `runners`, `runs` | `auth`, `commands`, `effort`, `kernel`, `performance`, `providers`, `sessions`, `skills`, `subagents`, `tools`, `tui`, `workflows` |
| `commands` | — | `tui` | `background`, `cli`, `config`, `effort`, `memory`, `mentions`, `plugins`, `project_bootstrap`, `release_notes`, `runners`, `schedules`, `skills`, `tools`, `tui`, `user_state`, `workflows`, `worktrees` |
| `config` | `kernel`, `tools` | `cli`, `config_template`, `subagents`, `tools` | `effort`, `plugins`, `security`, `skills`, `subagents` |
| `config_template` | `config` | `project_bootstrap` | — |
| `effort` | — | `agents`, `subagents` | — |
| `kernel` | `supervised_tasks` | `config`, `runners`, `security`, `tools`, `workflows` | — |
| `memory` | `supervised_tasks` | `runners`, `subagents`, `tui` | `config`, `runners`, `subagents`, `tui` |
| `mentions` | — | `tui` | `tools`, `tui` |
| `modes` | `tools` | — | `plugins` |
| `performance` | — | — | `tui` |
| `providers` | — | — | `runners`, `tools` |
| `plugins` | `runners`, `tools`, `workflows` | `agent_tools`, `cli`, `runners`, `testing`, `workflows` | `agent_tools`, `commands`, `skills`, `subagents` |
| `project_bootstrap` | `config_template`, `tools` | `cli` | — |
| `reactive` | — | `background`, `tools`, `tui` | — |
| `release_notes` | — | — | `tools` |
| `result_contracts` | — | `agents`, `subagents` | — |
| `runners` | `background`, `cli`, `kernel`, `memory`, `plugins`, `skills`, `subagents`, `supervised_tasks`, `tools`, `tui`, `workflows` | `background`, `cli`, `plugins`, `runs`, `schedules`, `session_service`, `subagents`, `testing`, `tui`, `user_state`, `workflows`, `worktrees` | `ads`, `agent_tools`, `agents`, `auth`, `commands`, `config`, `effort`, `mentions`, `providers`, `schedules`, `session_service`, `sessions`, `testing`, `user_state` |
| `runs` | `background`, `cli`, `runners` | `cli` | `config`, `tui`, `workflows`, `worktrees` |
| `schedules` | `background`, `runners` | `cli`, `tui` | `tui`, `worktrees` |
| `security` | `kernel` | `subagents` | `config` |
| `session_service` | `runners` | `cli` | `background`, `kernel` |
| `sessions` | `types` | `tui` | — |
| `skills` | `tools` | `runners`, `subagents`, `workflows` | `plugins`, `runners` |
| `subagents` | `config`, `effort`, `memory`, `result_contracts`, `runners`, `security`, `skills`, `tools`, `workflows`, `worktrees` | `runners`, `tui` | `background`, `kernel`, `plugins`, `runs`, `supervised_tasks`, `tui` |
| `supervised_tasks` | — | `kernel`, `memory`, `runners`, `tools` | — |
| `testing` | `plugins`, `runners`, `tools` | — | `agent_tools`, `agents`, `config`, `kernel`, `mentions`, `tui`, `workflows` |
| `tools` | `config`, `kernel`, `reactive`, `supervised_tasks` | `agent_tools`, `agents`, `background`, `config`, `modes`, `plugins`, `project_bootstrap`, `runners`, `skills`, `subagents`, `testing`, `tui`, `workflows` | `background`, `runners`, `tui` |
| `tui` | `agents`, `background`, `commands`, `memory`, `mentions`, `reactive`, `runners`, `schedules`, `sessions`, `subagents`, `tools`, `worktrees` | `background`, `runners` | `cli`, `config`, `modes`, `plugins`, `release_notes`, `session_service`, `skills`, `workflows` |
| `types` | — | `sessions` | — |
| `user_state` | `runners` | — | — |
| `workflows` | `agent_tools`, `background`, `kernel`, `plugins`, `runners`, `skills`, `tools`, `worktrees` | `plugins`, `runners`, `subagents` | `agents`, `commands`, `config`, `memory`, `mentions`, `runs`, `subagents`, `tui` |
| `worktrees` | `background`, `runners` | `cli`, `subagents`, `tui`, `workflows` | `tools` |

## What the graph shows

**Foundations import nothing of agenthicc.** `effort`, `reactive`,
`result_contracts`, `supervised_tasks`, `types`, `auth`, `mentions` and
`commands` have no module-level import of another agenthicc package. The
kernel imports only `supervised_tasks`.

**There is one large cycle, and it is the runtime.** At module level these
twelve packages form a single strongly connected group:

`agent_tools`, `background`, `cli`, `plugins`, `runners`, `runs`, `schedules`,
`session_service`, `subagents`, `tui`, `workflows`, `worktrees`.

Any one of them can reach any other by following module-level imports. The
directly mutual pairs, with the imports that create each direction:

| Pair | First direction | Second direction |
|---|---|---|
| `runners` / `tui` | `runners` imports TUI presentation types (`RunningTool`, tool summaries, `tool_verb`) | `tui/runtime` imports `runners.process_lease` and `runners.usage_ledger` |
| `runners` / `workflows` | `runners` imports `workflows.checkpoint` and `workflows.plugin` | Workflow runners import `_run_agent_turn`, the prompt contract and `process_lease` |
| `runners` / `subagents` | `runners/workflow_phase_subagents.py` imports `subagents.delivery` and `subagents.phase` | `subagents` imports the skill-aware runner, the tool boundary and authored outcomes |
| `runners` / `background` | `runners/hosted_view.py` imports background models, queue and store | `background` imports `runners.process_lease` |
| `runners` / `plugins` | `runners/authored.py` imports `plugins.authored` and `plugins.trust` | `plugins` imports `runners.process_lease` |
| `runners` / `cli` | `runners/hosted_session.py` imports `cli.context` | `cli/commands/sessions.py` imports `runners.session_lease` |
| `background` / `tui` | `background/hosted_runtime.py` imports `SendMessageCommand` | The agents hub and attention routing import background models, inbox and store |
| `background` / `cli` | `background/worker.py` imports `cli.context` | `cli/commands/` import background models and services |
| `cli` / `runs` | `cli/commands/runs.py` imports `runs.cli` | `runs/cli.py` imports `cli.context` |
| `plugins` / `workflows` | `plugins/authored.py` imports `workflows.authoring.verdict` | Authoring workflows import `plugins.authored` and its types |

Two modules account for many of these edges. Neither is specific to the package
it lives in:

- **`runners/process_lease.py`** holds the file-locking and atomic-write
  primitives (`InterProcessLock`, `atomic_replace`, `directory_fsync`).
  `background`, `plugins`, `tui`, `workflows`, `worktrees`, `schedules`, `runs`
  and `session_service` import it, which is the second direction of four of the
  pairs above.
- **`cli/context.py`** holds `CLIContext` and `CLIFlags`. `background`,
  `runners` and `runs` import it to rebuild a session's launch context.

Moving either into a foundation module would remove those edges without
changing behaviour. That is an observation, not a decision recorded anywhere.

**A second, small cycle:** `config` and `tools`. `config.py` imports
`tools.mcp_server_config.McpServerConfig`; several tools import settings types
and constants from `config`.

**What this means when you change code:**

- Moving a module-level import into this group is free. Adding a module-level
  import from a foundation package (`kernel`, `effort`, `reactive`, …) into the
  group is not: it would create a cycle where there is none.
- A new import on the path to the first prompt should be lazy. The first-prompt
  module budget is a tested ratchet with no tolerance.
- The direction to protect is downward. `kernel`, `memory`, `tools` and
  `security` should not gain module-level imports of `tui`, `workflows` or
  `background`.

## The script

Run it from the repository root: `python3 depmap.py`.

```python
"""Print the import graph between the packages of src/agenthicc as Markdown."""
import ast
import collections
import pathlib

ROOT = pathlib.Path("src/agenthicc")


def unit(path: pathlib.Path) -> str:
    parts = path.relative_to(ROOT).parts
    return parts[0] if len(parts) > 1 else parts[0].removesuffix(".py")


eager: dict[str, set[str]] = collections.defaultdict(set)
lazy: dict[str, set[str]] = collections.defaultdict(set)
units: set[str] = set()
for file in ROOT.rglob("*.py"):
    source = unit(file)
    units.add(source)
    tree = ast.parse(file.read_text())
    top_level = {id(node) for node in tree.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules = [node.module]
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        for module in modules:
            parts = module.split(".")
            if parts[0] == "agenthicc" and len(parts) > 1 and parts[1] != source:
                (eager if id(node) in top_level else lazy)[source].add(parts[1])

used_by: dict[str, set[str]] = collections.defaultdict(set)
for source, targets in eager.items():
    for target in targets:
        used_by[target].add(source)

print("| Package | Imports at module level | Imported at module level by | Imports lazily only |")
print("|---|---|---|---|")
for name in sorted(units - {"__init__"}):
    cell = lambda names: ", ".join(f"`{n}`" for n in sorted(names)) or "—"
    print(f"| `{name}` | {cell(eager[name])} | {cell(used_by[name])} | {cell(lazy[name] - eager[name])} |")
```
