---
title: "ARCH-00: Evaluation of the repository against three goals"
status: Proposed
created: 2026-11-29
baseline: main at 750d00b
---

# ARCH-00 — Evaluation

## 1. Baseline

| Area | Files | Lines |
|---|---|---|
| `src/` | 462 | 200,551 |
| `tests/` | 636 | 160,883 |
| `prds/` | 409 | 169,303 |
| `docs/` | 65 | 23,618 |
| `llms-full.txt` | 1 | 8,733 |
| `skills/`, `knowledge/`, `research/`, `scripts/` | 30 | 6,599 |
| `architecture/` | 17 | 1,759 |

Source and tests are in a ratio of 1 to 0.8. Documents outweigh source: `prds/`
alone is 84% of the size of `src/`.

Thirteen source files are over 2,000 lines. The four largest classes are
`TUISession` (5,434 lines), `AgentsHub` (4,248), `AgentTurnRunner` (2,766) and
`BackgroundSupervisor` (2,614). 85 functions are longer than 150 lines and 20
are longer than 300.

## 2. Method

Each finding in ARCH-01 to ARCH-05 rests on one of these measurements. All were
run from the repository root.

| Measurement | How |
|---|---|
| Package import graph | AST walk of every file under `src/agenthicc`, separating module-level imports from imports inside functions or `TYPE_CHECKING` (the script is in `architecture/16-dependency-map.md`) |
| Unimported modules | For each module, a search of every other source file for its dotted name, its relative name and string references; then the same search in `tests/`, `docs/`, `pyproject.toml`, `noxfile.py` |
| Unreferenced symbols | `vulture --min-confidence 60`, then each reported function, method, class and property re-checked: kept only if its name occurs exactly once in all of `src/` and is not decorated as a tool or property; split by whether `tests/` mentions it |
| Duplicated bodies | Hash of the AST of every function body of 8 lines or more |
| Reachability of a tool or backend | A search for any registration or call site outside the module and its tests |
| Sizes | `ast` node spans for classes and functions; `wc -l` for files |

A module counts as **unreachable** only when all three hold: no other source
module imports it, no registry or entry point names it, and no user document
describes it. A module that only tests import is unreachable.

Limits of the method, stated plainly:

- Name matching can miss a dynamic reference (`getattr`, an entry point built
  from a string). Each ARCH-01 item was therefore checked by hand as well.
- A method that lauren-ai calls by name (a callback override) looks unreferenced
  to this method. Such items are marked "verify" and not counted as certain.
- Line counts for a partial removal (a class inside a file) are node spans.
  Test-line counts are upper bounds: a test file that imports a removable module
  may also test other things.

## 3. Scorecard

### Goal 1 — features preserved

The repository has no single list of what a feature is. That is the main risk
to any reduction: a deletion can only be judged safe against a definition. The
user-reachable surface, counted today:

| Surface | Count | Defined in |
|---|---|---|
| Built-in agent tools | 62 | `agent_tools.__all__` |
| Built-in workflows | 11 | `workflows/registry.py` descriptors |
| Slash commands | 48 definitions | `commands/builtins.py` |
| CLI commands | the command index | `cli/manifest.py` |
| Kernel event types | 15 state, 18 projection | `kernel/reducer.py`, `kernel/events.py` |
| Subagent roles | 10 | `subagents/types.py` |
| Built-in agent definitions | 8 | `agents/builtin/` |
| Modes | Safe, Plan, Yolo | `tui/runtime/mode_manager.py` |
| Configuration keys | the generated template | `config_template.py` |

ARCH-06 turns this into a checked-in manifest and a test, so "no feature lost"
becomes something CI decides.

### Goal 2 — fewer lines and files

| Source of reduction | Source lines | Test lines | Files | Certainty |
|---|---|---|---|---|
| ARCH-01 unreachable code | about 3,900 | 3,000 to 6,000 | about 12, plus `coverage.json` | High |
| ARCH-02 duplicate concepts | 1,900 to 2,500 | follows the code | 3 | Medium: one item needs a design step, one a confirmed cut |
| ARCH-03 boundaries | about 0 | 0 | more files, smaller | n/a |
| ARCH-04 domain workflows | about 20,300 | about 6,200 | about 45 | High once decided |
| ARCH-05 documents and tests | up to about 180,000 | to be measured per file | up to about 300 | High once decided |

Without any decision from the owner: roughly 3% of source lines. With ARCH-04:
roughly 13%. The largest absolute reduction in the repository is documents, not
code.

### Goal 3 — clear responsibilities

What is sound:

- The kernel imports only one foundation module. The reducer is pure.
- Eight foundation modules import nothing else from the package.
- Tools reach their collaborators through task-local context, so a subagent can
  rebind them. That is a real boundary and it works.
- Exact code duplication is negligible: four duplicated bodies, about 180 lines.

What is not:

- Twelve packages form one module-level import cycle, with eleven directly
  mutual pairs. Moving two modules that do not belong where they live
  (`runners/process_lease.py`, `cli/context.py`) shrinks it to nine packages and
  seven pairs. The rest is real coupling between the session, workflows,
  subagents and the TUI (ARCH-03).
- `tui/runtime/` holds services that are not presentation. Eight non-TUI
  packages import its mode manager, session log and session export, 76 imports
  in all; `workflows` alone imports the mode manager 26 times.
- `TUISession` has 178 methods. 52 of them (2,002 lines) are workflow
  orchestration.
- Two parallel mode systems, and tools declared twice, mean a reader must learn
  which one is real.

## 4. Checked and not found

Recording these so the next review does not repeat them.

| Suspicion | Result |
|---|---|
| Widespread copy-paste | Not found. Four duplicated function bodies in the whole tree. |
| Dead CLI command modules | Not dead. `cli/commands/*` is discovered through the manifest. |
| `kernel` restore path unused | Used: `restore_from_log` has four source callers. |
| `subagents/replay.py` unused | Imported only by tests, but documented as an API in `docs/guides/subagents.md`. Kept. |
| `workflows/name_that_ui.py` unused | Used by `site_imitate`. It moves with that workflow in ARCH-04. |
| Outlook tools unused | Exported in `agent_tools.__all__`. They are a feature. |

## 5. Corrections to the architecture study

The review disproved three statements in `architecture/`. They are corrected in
the same change as this evaluation:

| File | Was | Is |
|---|---|---|
| `14-configuration-and-modes.md` | `modes/` defines the mode types the runtime uses | The runtime's types live in `tui/runtime/mode_manager.py`; `modes/` is an older parallel set |
| `06-tools-and-security.md` | Filesystem tools run behind `linux`, `s3` and `pyodide` backends | Only `linux` is reachable; nothing installs the router |
| `03-kernel.md` | Effects run through an `EffectExecutor` | They do, and the only executor does nothing |

## 6. What this evaluation did not do

- It changed no source file. Every reduction is a proposal.
- It did not measure runtime behaviour, performance or test duration.
- It did not review test quality file by file. ARCH-05 gives the method.
- It did not audit `prds/` content, only its size and status fields.
