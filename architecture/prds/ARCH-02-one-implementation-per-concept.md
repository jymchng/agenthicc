---
title: "ARCH-02: One implementation per concept"
status: Proposed
created: 2026-11-29
goals: [clear responsibilities, fewer lines, no regression]
decision_needed: none
---

# ARCH-02 — One implementation per concept

Each item below is a concept that exists twice. A reader has to work out which
copy is real, and a change has to be made in both or risks being made in the
wrong one. For each: what stays, what goes, and how the behaviour is pinned.

Estimated reduction: 1,900 to 2,500 source lines.

## 1. Two mode systems

| | `modes/` | `tui/runtime/mode_manager.py` |
|---|---|---|
| Types | `Mode`, `ModeRegistry`, `ModeManager`, `BUILTIN_MODES` | `RuntimeMode`, `ModeRegistry`, `ModeManager` |
| Used by the runtime | Only `plugin_loader.py` and the `Mode` dataclass a plugin exports | Everything: `SessionContext.mode_manager`, headless, workflows, schedules |
| Used by tests | `manager.py`, `registry.py`, `builtin.py` in five test files | yes |

The runtime's own code names the old side: `_load_legacy_plugins` adapts each
plugin `Mode` to a `RuntimeMode` "without consulting the legacy registry
internals".

**Stays:** `tui/runtime/mode_manager.py` as the one mode system, and the
plugin-facing `Mode` dataclass with `plugin_loader.py`, because user mode
plugins import `agenthicc.modes.Mode`.

**Goes:** `modes/manager.py` (145 lines), `modes/registry.py` (122),
`modes/builtin.py` (92), and their exports from `modes/__init__.py`.

**Pinned by:** the mode-plugin integration test that loads a real plugin file
through the runtime registry. Tests that exercise only the removed classes are
removed; tests that assert Safe, Plan and Yolo behaviour are pointed at the
runtime registry.

Saving: 359 lines, 3 files.

## 2. Every tool is declared twice

For the filesystem, command and git families, each tool has a class with a
JSON-schema `parameters` dict and an `execute` method, and a separate `@tool()`
function whose signature and docstring restate the same parameters and which
only calls the class.

| Family | Tools | Wrapper lines | Schema lines in classes |
|---|---|---|---|
| `tools/fs` | 21 | 628 | 128 |
| `tools/exec` | 9 | 184 | 104 |
| `tools/git` | 11 | 157 | 98 |
| Total | 41 | 969 | 330 |

lauren-ai builds the provider schema from the `@tool()` function, so the class
schema is not what the model sees. A parameter added to one and not the other is
a silent bug; the two already differ in wording.

**Stays:** the `@tool()` function as the single declaration, because it is the
one the provider reads.

**Goes:** the class-level `name`, `description` and `parameters`, and the class
indirection where the class has no other caller. The implementation body moves
into, or is called directly from, the function.

This is the one item here that needs a short design step first: the classes also
give tests a way to call a tool with an explicit context dict. The design must
keep that (for example a plain implementation function taking the context) so
the tests keep their direct entry point.

**Pinned by:** a snapshot of every tool's provider schema taken before the
change and compared after. ARCH-06 adds it. The existing tool tests keep
running against the implementation functions.

Saving: 700 to 1,000 lines.

## 3. A runner that subclasses its own predecessor

`workflows/reconstruct_site/runner.py` defines `ReconstructSiteRunner` as a
subclass of `phase_impl.py`'s `ReconstructSiteRunner`, imported as `PhaseRunner`.
Its docstring calls itself the "optimized compatibility implementation" and says
the original "remains importable for downstream code".

Five parent methods are overridden without calling `super()`, so 284 lines of
the parent never run: `run` (118), `resume` (113), `_research_gate` (39) and two
small ones.

**Stays:** one `ReconstructSiteRunner`.

**Goes:** the five dead parent methods and the two-class arrangement. The
project is not in production and has no downstream importer to keep compatible.

**Pinned by:** the existing reconstruct-site tests and the checkpoint topology
tests, which already import `ReconstructState` from `phase_impl`.

If ARCH-04 moves this workflow out of core, do this first or with it: moving a
workflow is easier once it is one class.

Saving: 284 lines certain; more once the two files are merged.

## 4. Kernel effects that nothing executes

The reducer returns `Effect` values (`emit_signal`, `update_tui`) for intent
events. `EventProcessor` runs them through an `EffectExecutor`. The only
implementation in the repository is `NoOpEffectExecutor`, and none of the four
places that construct an `EventProcessor` passes another. `EffectType` declares
seven kinds; three are ever produced.

So the kernel has an effect system that does nothing. The TUI is updated by the
bridge in `TUISession`, which subscribes to events.

**Stays:** events, the reducer, subscribers and sinks: the mechanism that works.

**Goes:** `Effect`, `EffectType`, `EffectExecutor`, `NoOpEffectExecutor`, the
effect lists in the reducer's return type, and the task the processor starts
per effect. `root_reducer` becomes `(state, event) -> state`.

This narrows a core type signature, so it touches every reducer test. It is
mechanical and the compiler finds every site.

**Pinned by:** the reducer and processor unit tests.

Saving: about 80 lines, and one concept fewer in the kernel.

While here: `AppState.tools` and `AppState.snapshot_index` have no reader outside
the kernel. `tools` is written by `ToolRegistered`, which `tools/mcp.py` emits.
Decide whether the kernel should know registered tools at all; if nothing reads
it, the event can become a projection event.

## 5. Legacy read paths

`CLAUDE.md` says: no compatibility shims, aliases or dual paths. The source has
13 functions and classes with `legacy` or `compat` in their name, and the word
`legacy` on 332 lines in 70 files.

| Symbol | Module | What it keeps alive |
|---|---|---|
| `_load_legacy_plugins` | `tui/runtime/mode_manager.py` | Item 1 above |
| `_legacy_adapter`, `_legacy_context` | `tools/executor.py` | Class-based tools called with a context dict (item 2) |
| `_remove_legacy_session`, the `.agenthicc/sessions.json` index | `sessions.py` | A project-local session index beside the canonical one in `~/.agenthicc/sessions/` |
| `_legacy_summary`, `_legacy_args` | `tui/runtime/session_log.py` | Replay of transcripts in an older event shape |
| `_import_legacy` | `runners/usage_ledger.py` | Usage records in an older shape |
| `_legacy_token_events` | `runners/tui_session.py` | The same, at session start |
| `_legacy_metadata` | `session_service/store.py` | Older session metadata files |
| `project_legacy_repair`, `_project_legacy_recovery` | `runners/` | An older recovery record |
| `_legacy_goal_id`, `_sync_legacy_views` | `workflows/goal_flow/runner.py` | An older goal-list shape |

These split into two kinds, and only one is free to remove:

- **Code-shape compatibility** (the first two rows): remove with items 1 and 2.
- **On-disk compatibility** (the rest): these read files written by earlier
  versions. Removing them means a session, usage ledger or goal run created
  before the change can no longer be resumed or replayed. That is a regression
  for anyone holding such files.

**Recommendation:** remove the on-disk readers only together with a stated cut:
a version below which stored sessions are not read, announced in `CHANGELOG.md`.
The project is described as not in production, which makes the cut cheap now and
expensive later. This is a judgement about the owner's own saved sessions, so
ARCH-06 lists it as a point to confirm before the change, not a default.

Saving: 300 to 600 lines, depending on the cut.

## 6. Small duplicates

| Duplicate | Where | Action |
|---|---|---|
| `_transition_failure` (14 lines) | `workflows/code_plan/phase_tools.py`, `workflows/create_workflow/phase_tools.py` | Move to `workflows/phase_lifecycle.py` |
| `_validate_identifier` (8 lines) | `runners/session_conversation.py`, `runners/workflow_checkpoint_store.py` | One copy in the foundation module of ARCH-03 |
| Lazy `__getattr__` (9 lines) | `background/__init__.py`, `kernel/__init__.py`, `memory/__init__.py` | One helper |
| `sessions.py` and `tui/runtime/session_log.py` | Both maintain a session index | Merge into the session-log module when the legacy index goes (item 5) |

Saving: about 100 lines.

## Order within this PRD

1. Item 1 (modes): self-contained, proves the approach.
2. Item 6 (small duplicates).
3. Item 4 (kernel effects): mechanical.
4. Item 3 (reconstruct-site): before ARCH-04.
5. Item 2 (tools): after its design step and the schema snapshot.
6. Item 5 (legacy readers): last, after the cut is confirmed.

## Acceptance criteria

1. For each removed symbol, `grep -rn "<OldSymbol>" src/ tests/ docs/` returns
   nothing.
2. The provider schema of every built-in tool is byte-identical before and after
   item 2.
3. The feature manifest of ARCH-06 is unchanged.
4. No new `Any`, no `# type: ignore` added to make a merge compile; the
   type-audit ratchet does not regress.
5. Mode plugins written against `agenthicc.modes.Mode` still load.
