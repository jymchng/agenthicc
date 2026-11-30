---
title: "ARCH-03: Put each responsibility in one named place"
status: Proposed
created: 2026-11-29
goals: [clear responsibilities, no regression]
decision_needed: none
---

# ARCH-03 — Component boundaries

This PRD removes almost no lines. It makes the code say what the architecture
study had to explain: which component owns what. Every change here is a move or
a split with no change in behaviour.

## 1. The import cycle, measured

Twelve packages form one module-level import cycle with eleven directly mutual
pairs (`architecture/16-dependency-map.md`). Each proposed move was simulated on
the real import graph:

| Step | Packages in the largest cycle | Mutual pairs |
|---|---|---|
| Today | 12 | 11 |
| Move `runners/process_lease.py` to a foundation module | 11 | 10 |
| Also move `cli/context.py` to a foundation module | 9 | 7 |
| Also move `tui/runtime/` out of the TUI package | 10 (the new package joins it) | 7 |

Two things follow, and the second matters as much as the first:

- Two module moves take `cli`, `runs` and `session_service` out of the cycle.
  That is worth doing and is nearly free.
- **Moves alone do not dissolve the cycle.** Nine packages stay mutually
  dependent: `runners`, `workflows`, `subagents`, `tui`, `background`,
  `plugins`, `schedules`, `worktrees`, `agent_tools`. That coupling is real: a
  turn spawns subagents and a subagent runs a turn; the session runs workflows
  and workflows call the turn runner. It is reduced by the splits in section 3,
  not by renaming directories.

## 2. Moves

### 2.1 File-safety primitives

`runners/process_lease.py` holds `InterProcessLock`, `atomic_replace`,
`directory_fsync` and JSON read helpers. It has nothing to do with running a
session. Ten packages import it: `background`, `plugins`, `runs`, `schedules`,
`session_service`, `tui`, `workflows`, `worktrees`, `user_state` and `runners`
itself.

Move it to a top-level foundation module beside `supervised_tasks.py` (for
example `agenthicc/fsio.py`). It imports nothing from the package, so it becomes
a leaf. `_validate_identifier`, duplicated in two runners modules, goes with it.

### 2.2 Launch context

`cli/context.py` holds `CLIContext` and `CLIFlags`: how a session was asked to
start. `background/worker.py`, `runners/hosted_session.py` and `runs/cli.py`
import it to rebuild that context, which is the only reason those three packages
depend on `cli`.

Move the two types to a foundation module. `cli` then depends on the runtime and
nothing depends on `cli`.

### 2.3 Runtime services that live in the TUI package

`tui/runtime/` is imported by eight non-TUI packages, 76 imports in all:

| Module | Importers outside `tui` | It is |
|---|---|---|
| `mode_manager.py` | `workflows` (26), `runners` (6), `cli` (3), `subagents`, `schedules`, `commands`, `testing` | The mode system, used by headless runs and by schedule validation |
| `session_export.py` | `background` (8), `subagents` (6), `cli` (3) | Redacted session export |
| `session_log.py` | `runners` (7), `background` (2) | The session index and conversation event log |
| `commands.py` | `runners`, `runs` | The command bus types |

None of these draws anything. Move them to a package named for what they are
(for example `agenthicc/session/`), leaving `tui/` as presentation only. The
simulation shows this does not shrink the cycle; the reason to do it is that a
scheduled workflow should not have to import the terminal UI to validate a mode.

This is the largest mechanical change in the PRD: 76 import lines. It should be
one commit that only moves and re-imports.

## 3. Splits

### 3.1 `TUISession`

5,434 lines, 178 methods, in a file of 8,028 lines. Grouped by what the methods
are named for:

| Concern | Methods | Lines |
|---|---|---|
| Workflow orchestration (stack, frames, phases, recovery, checkpoints) | 52 | 2,002 |
| Subagent notices and wake scheduling | 23 | 279 |
| Input queue and routing | 10 | 262 |
| Background and hosted handoff | 6 | 106 |
| Terminals | 6 | 89 |
| Model, effort, profile | 5 | 80 |
| Everything else | 76 | 2,385 |

Plus 31 module-level functions (1,804 lines), most of them session
construction.

Proposed seams, in the order that carries least risk:

1. **Session construction** leaves the file: the module-level builders become
   `runners/session_builder.py`. No class changes.
2. **`WorkflowSessionController`**: the 52 workflow methods and their state. It
   is the largest single concern and already has a clean inward interface (the
   workflow stack and handle).
3. **`NoticeScheduler`**: the 23 notice and wake methods. PRD-270 showed this
   logic is subtle and deserves a class that can be tested without a full
   session.

`TUISession` keeps input routing and the kernel-to-TUI bridge, which is what its
docstring says it is.

The rule for each split: move methods and their fields together, keep the public
method names on `TUISession` as one-line delegations only while callers are
updated in the same change, then delete the delegations. No delegation survives
the PRD, per "Replace, don't layer".

### 3.2 Other oversized units

| Unit | Size | Seam |
|---|---|---|
| `AgentsHub` (`tui/workspace/agents_hub/hub.py`) | 4,248 lines | By tab: running, attention, history, library. The package already has `model.py`, `render.py`, `detail.py`. |
| `AgentTurnRunner` | 2,766 lines | Agent and tool-surface assembly (`_build_agent`) is one long method; the tool-boundary runner class is defined inside it |
| `BackgroundSupervisor` | 2,614 lines | Admission and queue policy apart from process supervision; `queue.py` already holds the pure policy |
| `run_worker` (`background/worker.py`) | one function, 978 lines | Setup, the turn loop and teardown |
| `make_spawn_subagents_tool` (`subagents/tool.py`) | one function, 935 lines | Validation, policy snapshot and the tool body |
| `config.py` | 3,408 lines, one module | Settings dataclasses, parsing, environment overlay, `load_config`. A `config/` package with the same public names |

85 functions exceed 150 lines and 20 exceed 300. This PRD does not propose a
blanket limit: a long state-machine method can be clearer than five fragments.
It proposes the six units above because each mixes more than one responsibility.

## 4. Boundary rules to add as tests

A boundary that is not tested decays. Three checks, each a few lines over the
import graph the dependency script already builds:

1. **Foundation modules import nothing from the package:** `kernel`, `effort`,
   `reactive`, `supervised_tasks`, `result_contracts`, `types`, and the new
   foundation modules.
2. **Nothing imports `cli` at module level** once section 2.2 lands.
3. **No package below the session imports `tui` at module level:** `kernel`,
   `memory`, `tools`, `security`, `config`.

These fail a pull request that reintroduces a dependency this PRD removed.

## Acceptance criteria

1. The dependency script reports a largest cycle of at most 9 packages and at
   most 7 mutual pairs after section 2.
2. `architecture/16-dependency-map.md` is regenerated in the same change.
3. No behaviour change: the full unit, integration and e2e suites pass with no
   test edited except for import paths.
4. The first-prompt module budget does not grow.
5. The three boundary tests exist and pass.
6. No file in `runners/` exceeds 4,000 lines after section 3.1.

## Risks

| Risk | Mitigation |
|---|---|
| A large move conflicts with every open branch | Do section 2 moves when few branches are open; one commit per move; nothing else in the commit |
| A split changes behaviour by accident | Move-only commits, reviewed with `git diff --color-moved` |
| The first-prompt budget counts modules and a split adds one | Splits of lazily imported code add nothing to the first prompt; check the budget per commit |
| `TUISession` tests reach into private attributes | They are updated in the same commit; the count of such accesses should fall, which is the point |
