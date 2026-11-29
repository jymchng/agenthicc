---
title: "PRD-271: create_workflow Authors One Module per Phase, Not One Large runner.py"
status: Proposed
version: 0.1.0
created: 2026-11-29
scope: "the package layout create_workflow instructs, templates, and validates for a generated workflow: where phase prompts, transition tools, gates and phase methods live, and how large one file may be"
related_prds:
  - PRD-262 # Canonical package authoring
  - PRD-263 # Patch-oriented repair (proposed; depends on small files)
  - PRD-272 # A structured phase plan (the design-time half of this)
  - PRD-273 # create_workflow tool surface audit
tags:
  - create_workflow
  - authoring
  - workflows
---

# PRD-271 — One module per phase

## 1. The question, and the answer

> Is it good to fix the gap that `create_workflow` does not tell the agent to
> write phases as functions in separate files?

**Yes.** And the gap is stronger than a missing instruction: `create_workflow`
tells the agent to do the opposite. Fixing it is cheap, because the loader and
the validator already accept the split layout. Section 3 shows both.

One correction to the framing changes the design. Moving only the phase
*functions* out would barely shrink `runner.py`: in the example below they are
237 of 4,180 lines. What fills the file is everything that belongs to each
phase (its prompt, its transition tools, its gate) plus shared plumbing. So the
unit to move is the **phase module**: prompt, tools, gate and function together.

## 2. Evidence

### 2.1 What a generated workflow looks like

`/root/youtube_projects/.agenthicc/workflows/make_youtube_short/`, authored
through `create_workflow` (its authoring lease is in `.authoring-locks/`),
fifteen phases.

`runner.py`: 4,180 lines, 182 KB. First commit 2,895 lines; nine later commits
grew it.

| What is in `runner.py` | Lines | Share |
|---|---|---|
| Runner class: gates (`_gate_*` and their helpers) | 651 | 16% |
| Runner class: lifecycle, dispatch, retry, checkpoint plumbing | 898 | 21% |
| Runner class: the fifteen phase methods, `run`, `resume` | 237 | 6% |
| Module-level functions: 43, mostly per-phase tool factories (`_make_*_tools`) | 1,104 | 26% |
| Module-level annotated constants: phase prompts (20 strings, 27,500 characters) | 443 | 11% |
| Plugin class, including a 147-line checkpoint codec | 379 | 9% |
| State enum, context, params, imports, other | 468 | 11% |

The author did split what it was not told to keep together: the package has
ten sibling subpackages (`qa/`, `stock/`, `render/`, `build/`, `resources/`,
`tts/`, …) and `runner.py` imports eight of them. So the model is willing to
split. It kept in `runner.py` exactly what the instructions said to put there.

### 2.2 What create_workflow instructs

All in `src/agenthicc/workflows/create_workflow/`:

| Source | Text |
|---|---|
| `runner.py`, `_RUNNER_GUIDE` | "WRITE THE WORKFLOW'S OWN RUNNER INSIDE THE SAME FILE. This is the default and strongly preferred shape" |
| `definition.py`, generate phase | "Put the module docstring, imports, plugin class, every approved PhaseSpec, and the approved state-machine runner in runner.py — state enum, context dataclass, one async method per state, the while/match driver in run(), resume(), the phase tool factories, and build_runner() returning it." |
| `runner.py`, `_GENERATE_PROMPT` | A numbered procedure: `write_file` the first `runner.py` chunk, then `append_file(runner.py, …)` for each following chunk of "roughly 60-80 lines" |
| `inspection_tools.py`, `show_workflow_template` | One 627-line `runner.py` for a three-phase workflow. `show_example_workflow` returns the same source |
| `inspection_tools.py`, `describe_runner_pattern` | Reference implementations: `code_plan.runner` and `create_workflow.runner`, 1,107 and 2,081 lines |
| `docs/guides/workflows.md` | Documents the chunked `runner.py` write as the intended procedure |

Nothing mentions a per-phase module. The only sibling file named is `tools.py`.

### 2.3 What already works (measured)

The shipped template was written to a package and validated with the settings
`create_workflow` itself uses (`strict_cache_contract=True`, `authored=True`).
Then it was split mechanically: the tool factories to `tools.py`, each phase
method's body to `phases/<name>.py` as a function the method delegates to.

| Layout | Files | Largest file | Validation |
|---|---|---|---|
| As shipped | `runner.py` 627 | 627 | pass, every category |
| Split | `runner.py` 496, `tools.py` 72, `phases/plan.py` 55, `phases/verify.py` 69, `phases/report.py` 39 | 496 | pass, every category |

Why it passes without any change: `workflows/loader.py` executes a directory
plugin as a temporary package so relative imports work, and
`validation.py` reads every `*.py` in the package and runs its source checks
over all of them joined together. No rule requires a symbol to be in
`runner.py` except the entry point itself.

So no engine change is needed. The change is to instructions, the template and
one new validator rule.

### 2.4 Why the size matters in practice

- **Writing.** With chunks of 60 to 80 lines, a 4,180-line file is more than
  fifty `append_file` calls to one file, in order, with no way to fix an early
  chunk except rewriting from the start (the prompt forbids that: "Never
  re-write runner.py from the start after appending").
- **Repair.** The generation phase has `write_file`, `append_file`,
  `make_directory` and `read_file`. There is no patch or replace tool (PRD-263
  proposes one and is not implemented). A rejected package is repaired by
  rewriting whole files, so the cost of a repair is the size of the file the
  defect is in.
- **Reading.** Every later change to one phase loads the whole file into
  context.
- **Review.** A validation error names a file; in a monolith that locates
  nothing.

## 3. Design

### 3.1 The layout contract

```
.agenthicc/workflows/<name>/
├── runner.py          # entry point: plugin class, PhaseSpecs, runner class
│                      # with run(), resume() and the dispatch loop only
├── state.py           # state enum, context dataclass, checkpoint codec
├── contract.py        # CACHE_CONTRACT and other stable text
├── phases/
│   ├── __init__.py
│   └── <phase>.py     # one per phase: PROMPT, make_tools(), gate(), run()
└── <domain>/          # workflow-specific logic, as authors already do
```

A phase module exports a fixed, small interface:

| Name | What |
|---|---|
| `PROMPT` | The phase's prompt text |
| `make_tools(event, data)` | Its transition tools |
| `run(runner, ctx, memory)` | The phase: calls `runner.run_phase(...)`, checks the event, returns the next state |
| `gate(runner, ctx)` | Optional: the runner-owned verification for this phase |

The runner's per-state method becomes a two-line delegation, so the
`while`/`match` driver, `resume()` and the checkpoint boundary stay in one
place where the validator already looks for them.

`runner.py` stays the entry point and keeps the plugin class, because the
loader, the manifest check and the docs all key on it.

### 3.2 Instructions

Replace the "same file" guidance in `_RUNNER_GUIDE`, `_GENERATE_PROMPT` and the
plugin's generate prompt with the layout contract, and replace the chunked
append procedure with: write `state.py`, `contract.py`, then one phase module at
a time, then `runner.py` last. Each file fits in one or two `write_file` calls.

Order matters for recovery: after an interrupted generation the files on disk
are whole modules, not a prefix of one.

### 3.3 Template and example

`show_workflow_template` returns the package: a mapping of path to source for
the split layout, validated in CI exactly as the single file is today. The
existing test that validates the template keeps running against it.

### 3.4 A size budget in the validator

A new check in `validation.py`, reported under its own category so it can never
be confused with a correctness failure:

| Condition | Result |
|---|---|
| Any authored `.py` file over 800 lines | Warning naming the file and its largest definitions |
| `runner.py` over 600 lines | Warning |
| Any authored `.py` file over 1,500 lines | Error in strict (authored) mode |
| A phase in the plugin's `phases` with no `phases/<name>.py` | Warning in strict mode |

The numbers are proposals; section 6 asks for a decision. They are limits on
what `create_workflow` will publish, not on what the loader will load: an
existing or hand-written workflow of any size keeps working.

### 3.5 Documentation

`docs/guides/workflows.md` and `docs/guides/custom-workflows-and-config.md`
describe the layout, and the chunked-append paragraph is removed.

## 4. What does not change

- The loader, checkpoint format, phase lifecycle helpers, transition-tool
  contract and prompt-cache contract.
- Hand-written and already-published workflows. `make_youtube_short` continues
  to load; it is not migrated by this PRD.
- Single-file legacy plugins (`<name>.py`).

## 5. Acceptance criteria

1. No prompt, guide, template or tool output in `create_workflow` tells the
   author to put phases, tools or prompts in `runner.py`.
2. The template package validates in strict authored mode, in CI.
3. A generated package whose `runner.py` exceeds the error threshold is rejected
   with a message naming the file and the definitions to move.
4. A package with one module per phase and a `runner.py` under the warning
   threshold produces no layout warning.
5. A resumed generation after an interruption continues from whole files.
6. `make_youtube_short` and every built-in workflow still load and validate
   outside strict authored mode.
7. An end-to-end authoring run with a scripted model produces the split layout
   and publishes.

## 6. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Thresholds | The numbers in 3.4, or others | Start with warnings only for one release, then turn on the error |
| Is the per-phase module mandatory? | Required; or recommended with the size budget as the only hard rule | Recommended plus size budget. A three-phase workflow with tiny phases does not need five files |
| Prompts in the phase module or in `contract.py`? | With the phase; or all together | With the phase: a prompt changes with its tools |
| Migrate `make_youtube_short`? | Leave; or a follow-up authoring run | Leave. It is the owner's workflow; offer it as the first real test of repair once PRD-263 lands |

## 7. Risks

| Risk | Mitigation |
|---|---|
| A stricter validator rejects packages that pass today | Warnings first; errors only in strict authored mode |
| More files means more `write_file` calls | Fewer in total than the chunked appends they replace, and each is independent |
| Circular imports between `runner.py` and phase modules | Phase modules receive the runner as an argument and import `state.py`, never `runner.py`; the template shows it |
| The model ignores the layout | The size budget is the enforcement; PRD-272's phase plan makes the expected file list explicit |

## 8. Not verified

- How a live model responds to the new instructions. The experiment in 2.3
  proves the layout is accepted, not that a model will produce it.
- The split experiment used the three-phase template. A workflow with
  cross-phase gates may need shared helpers in a `gates.py`; the contract allows
  it but no example was built.
- That `make_youtube_short` would validate in strict mode today, in any layout.
