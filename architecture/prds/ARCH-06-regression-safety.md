---
title: "ARCH-06: Regression safety and the order of work"
status: Proposed
created: 2026-11-29
goals: [no regression]
decision_needed: confirm two points before ARCH-02 item 5 and ARCH-04
---

# ARCH-06 — Regression safety and sequencing

"All the features must be preserved" can only be checked against a list of
features. The repository has none. This PRD creates one, makes CI compare
against it, and orders the other PRDs so that the safest work comes first.

## 1. The feature manifest

A generated, checked-in file that lists every name a user can reach. A test
regenerates it and fails when it differs from the checked-in copy. A reduction
PR that removes nothing reachable leaves it byte-identical; a PR that changes
it must say so and why.

| Section | Source of truth | Today |
|---|---|---|
| Agent tools: name, capability, provider schema | `agent_tools.__all__` and each `@tool()` | 62 tools |
| Workflows: name, phases, mode bindings, parameters, per-phase capabilities | `workflows/registry.py` descriptors | 11 |
| Slash commands: name, aliases, argument hint | `UnifiedCommandRegistry` after built-ins load | 48 definitions |
| CLI commands: path and flags | the command index built from `cli/manifest.py` | the index |
| Kernel events: type, state or projection, schema version | `_HANDLERS`, `PROJECTION_EVENT_TYPES`, `EVENT_SCHEMA_VERSIONS` | 15 and 18 |
| Subagent roles: name, tool allow-list | `subagents/types.py` | 10 |
| Agent definitions | `agents/builtin/` | 8 |
| Modes: name, blocked capabilities, approval set | `tui/runtime/mode_manager.py` | 3 |
| Configuration: every section and key with its default | `config_template.py` | the template |
| Public Python symbols | each package's `__all__` | checked today by `llms_check` |

This is a list of names and shapes, not of behaviour. It catches a feature that
disappears. It does not catch one that still exists and now does the wrong
thing; the test suites do that.

Two properties make it trustworthy:

- **Generated, never edited.** The test writes the file; a human only commits
  it.
- **Reviewed as a diff.** A change to the manifest is visible in the pull
  request as added or removed lines, in words a reviewer can read.

It replaces nothing. It is the missing first gate.

## 2. Gates for every reduction PR

In addition to the gates in `CLAUDE.md` (lint, format, mypy, type audit, unit,
integration, e2e, coverage, workflow recovery):

| Gate | Catches |
|---|---|
| Feature manifest unchanged, or changed with a stated reason | A reachable feature removed |
| Tool schema snapshot byte-identical (ARCH-02 item 2) | A tool's parameters changed while merging its two declarations |
| Coverage floor not lowered | Tests removed that were covering live code |
| Type-audit ratchet not regressed | A merge patched with `Any` or `# type: ignore` |
| First-prompt module budget not grown | A split or move that loads more at startup |
| `grep -rn "<OldSymbol>" src/ tests/ docs/` empty | A removal that left a reference or a shim |
| Dependency script: cycle size and pair count not grown (ARCH-03) | A boundary that was restored by accident |
| `nox -s workflow_recovery` | A checkpoint that an older run can no longer resume |

And three rules about the shape of the work:

1. **One kind of change per commit.** A move, a deletion or a behaviour change,
   never two. A move-only commit can be reviewed with `git diff --color-moved`.
2. **Delete the module and its tests together.** Never leave a test of deleted
   code skipped.
3. **No shims.** A moved symbol's old import path is not kept as an alias. Every
   caller changes in the same commit.

## 3. Order of work

Ordered by risk, lowest first, with each step making the next safer.

| Step | PRD | Why here |
|---|---|---|
| 0 | ARCH-06 section 1 | Nothing else is checkable without the manifest |
| 1 | ARCH-01 | Removes only unreachable code; shrinks everything that follows |
| 2 | ARCH-02 items 1, 6, 4 | Self-contained merges; fewer concepts before the moves |
| 3 | ARCH-03 section 2 | Module moves, while the tree is smaller |
| 4 | ARCH-03 section 4 | Boundary tests, so the moves hold |
| 5 | ARCH-02 items 3, 2 | Need a design step and the schema snapshot |
| 6 | ARCH-03 section 3 | Class splits, the largest diffs |
| 7 | ARCH-02 item 5 | Needs a confirmed cut for stored sessions |
| 8 | ARCH-04 | Needs the owner's choice and the entry-point prerequisite |
| 9 | ARCH-05 | Independent; documents can move at any time |

Steps 0 to 6 need no decision from the owner.

## 4. Points to confirm before they are acted on

| Point | Why it is not a default |
|---|---|
| ARCH-02 item 5: stop reading session, usage and goal-run files written by earlier versions | Anyone holding such files loses the ability to resume them. Cheap now, but it is the owner's saved sessions. |
| ARCH-04: move the domain workflows | A feature leaves the core package, and the workflow plugin API becomes a public contract. |
| ARCH-05: move implemented PRDs out of the tree; generate `llms-full.txt` | Changes how history and API documentation are kept. |

## 5. Expected result

If steps 0 to 6 are done and nothing else:

| | Before | After |
|---|---|---|
| Source lines | 200,551 | about 194,700 to 195,100 |
| Source files | 462 | about 452, before the ARCH-03 splits add a few smaller ones |
| Test lines | 160,883 | about 155,000 to 158,000 |
| Largest import cycle | 12 packages, 11 mutual pairs | 9 packages, 7 pairs |
| Largest class | 5,434 lines | under 3,500 |
| Mode systems | 2 | 1 |
| Declarations per built-in tool | 2 | 1 |
| Features in the manifest | baseline | identical |

With ARCH-04 option C and the ARCH-05 recommendations as well: source about
174,000 lines, tests about 150,000, documents about 80,000 lines smaller.

These are estimates from node spans and file sizes. The source figures for
steps 1 and 2 are firm to within a few hundred lines. The test figures are
ranges because a test file is not always removed whole.

## 6. What would make this plan wrong

- A dynamic reference to a module ARCH-01 calls unreachable. The manifest and
  the suites are the check; removal is one module per commit so that a revert is
  one command.
- A callback that lauren-ai invokes by name and that the scan read as dead.
  ARCH-01 marks the three known candidates.
- A hidden consumer of the class-based tools outside this repository. None was
  found; the project is described as not in production.
