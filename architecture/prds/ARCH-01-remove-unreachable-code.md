---
title: "ARCH-01: Remove code that no user path can reach"
status: Proposed
created: 2026-11-29
goals: [fewer lines and files, no regression]
decision_needed: none
---

# ARCH-01 — Remove unreachable code

## Why this is first

It is the only reduction that cannot lose a feature by construction: nothing a
user can run, configure or read about is removed. It also follows the project's
own rule, "Replace, don't layer": several of these modules are what a
replacement left behind.

## The rule used

A module or symbol is removed only when all three are true:

1. No other source module imports it (module level or lazily).
2. No registry, manifest or entry point names it.
3. No user-facing document describes it as something to use.

Being imported by tests does not make code reachable. Its tests go with it.

## A. Whole modules

| Module | Lines | Evidence | Tests that go with it |
|---|---|---|---|
| `tools/tui_screenshot.py` | 768 | Defines a tool named `tui_screenshot`. Not in `agent_tools.__all__`, not in `session_tools`, not in the plugin registry, not in any guide or `llms-full.txt`. Imported by one test file. | `tests/unit/test_tui_screenshot.py` (316) |
| `tools/fs/s3.py` | 470 | Selected only through `BackendRouter.register`. No source module registers a backend. | `tests/unit/test_s3_backend.py` and part of `test_optional_backends_coverage.py` (890 together) |
| `tools/fs/pyodide.py` | 320 | Selected only by `BackendRouter`'s default under Emscripten. See the next row. | `test_optional_backends_coverage.py` (shared) |
| `tools/fs/router.py` | 144 | `configure_router` is called by one e2e test and by no source module; `get_router` has no caller. In a session, `tools/fs/agent_tools.py` always builds a `LinuxFilesystemBackend` from the workspace policy. Its own comment calls the router "legacy". | Fixture in `tests/e2e/test_fs_tools_e2e.py` |
| `tui/menu.py` | 314 | No source import. One test file. | `tests/unit/test_menu_system.py` (252) |
| `tui/reactive.py` | 106 | `_Observable` and `ReactiveProperty` have no source user. The reactive layer the TUI uses is the top-level `reactive.py` (`Signal`, `Computed`). | One test file (885 lines; some of it may cover other code) |
| `background/coverage_gate.py` | 24 | A script that runs pytest with a coverage threshold. Not called by `noxfile.py`, CI or the pre-push hook. | One test in `test_background_edges.py` |
| `coverage.json` (repository root) | 0 lines, 2.5 MB | A generated coverage report, tracked since one feature commit. Not read by `noxfile.py`, CI or any script. | none |

Subtotal: 2,146 source lines, 7 source files, one 2.5 MB artifact.

`tools/fs/backend.py` (the `FilesystemBackend` protocol) and `tools/fs/linux.py`
stay: they are what sessions use. With one implementation left, whether the
protocol is still worth having is a question for ARCH-02, not this PRD.

## B. Classes and layers inside live modules

| Symbol | Lines | Evidence |
|---|---|---|
| `AgenthiccToolExecutor` in `tools/executor.py` | 457 | No source module instantiates or imports it. The only name other code takes from the module is `_make_lauren_tool` (`plugins/registry.py`). lauren-ai's executor runs tools. Nine test files use it (1,681 lines, upper bound). |
| `HookRegistry` and `HookRunner` in `tools/hooks.py` | 96 | `runners/agent_turn.py` imports only `LifecycleHook` from the module. `run_before`, `run_after` and `run_error` are referenced by tests only. One test file (474 lines). |
| `modes/manager.py`, `modes/registry.py`, `modes/builtin.py` | 359 | Covered in ARCH-02, because removing them is a merge of two mode systems, not a plain deletion. Counted there. |

Subtotal: 553 source lines.

## C. Individual symbols

The dead-code scan, after the re-check described in ARCH-00:

| Class | Symbols | Lines | Largest |
|---|---|---|---|
| No reference in source or tests | 32 | 316 | `runs/store.py: project_session_attempt` (35), `memory/journal.py: fold_tool_exchange_recoveries` (31), `tools/sandbox.py: resolve_authorized` (25) |
| Referenced by tests only | 50 | 592 | `tui/runtime/session_log.py: restore_session` (72), `worktrees/coordinator.py: rebase_task` (27), `performance.py: check_budget_changes` (27) |

Three of the 32 look like callbacks lauren-ai may call by name
(`on_tool_exchange_started`, `on_tool_exchange_result_recorded`,
`finalize_turn_failure` in `memory/journaled.py`). They must be checked against
lauren-ai's `ShortTermMemory` before removal and are not counted as certain.

Some test-only symbols are real features that have simply never been wired
(`rebase_task`, the Outlook `excel_read_range`). Each needs a one-line decision:
wire it or remove it. Half-wired code is worse than either.

Subtotal: up to 908 source lines, of which about 870 are certain.

## Totals

| | Source lines | Files |
|---|---|---|
| A. Whole modules | 2,146 | 7, plus `coverage.json` |
| B. Classes and layers | 553 | 0 |
| C. Symbols | about 870 | 0 |
| ARCH-02's mode modules, listed here for the count | 359 | 3 |
| **Total** | **about 3,900** | **10 source files, 1 artifact** |

Tests: between 3,000 and 6,000 lines in about 12 files. The upper figure assumes
every test file that imports a removed module is removed whole, which is not
true of all of them.

## Why no feature is lost

| Removed | What a user loses |
|---|---|
| `tui_screenshot` tool | Nothing: no session offers it to a model |
| S3 and Pyodide backends, the router | Nothing: no configuration key or command selects them |
| `tui/menu.py`, `tui/reactive.py` | Nothing: no screen uses them |
| `AgenthiccToolExecutor`, `HookRunner` | Nothing: lauren-ai's executor and hook dispatch are the ones that run |
| `coverage_gate.py`, `coverage.json` | Nothing: neither is part of a gate |

If S3 or Pyodide filesystem access is wanted as a feature, the honest state
today is that it is not one: it cannot be turned on. The right response is a PRD
that wires it, not code kept in case.

## Acceptance criteria

1. Every module in table A is deleted, with its tests.
2. `grep -rn "<name>" src/ tests/ docs/` returns nothing for each removed module
   and class, as `CLAUDE.md` requires.
3. The feature manifest of ARCH-06 is unchanged.
4. `coverage.json` is removed from the index and added to `.gitignore`.
5. `pyproject.toml` no longer lists `agenthicc.tools.fs.pyodide` and
   `agenthicc.tools.fs.s3`.
6. The coverage floor still holds. Removing unreachable code and its tests
   should not lower the percentage for the code that remains; if it does, the
   removed tests were covering live code by accident, and that code needs a
   direct test before the removal lands.
7. The type-audit ratchet does not regress (it should improve).

## Risks

| Risk | Mitigation |
|---|---|
| A dynamic reference the search missed | Each table A module was also checked by hand for registration paths. Removal lands one module per commit so a revert is one command. |
| A removed test was the only cover for live code | Acceptance criterion 6 |
| Someone depends on the S3 backend out of tree | It was never reachable from a session. State the removal in `CHANGELOG.md`. |
