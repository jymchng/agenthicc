---
title: "PRD-271: create_workflow Authors One Module per Phase, Not One Large runner.py"
status: "Reverted (2026-11-30)"
version: 0.4.0
created: 2026-11-29
scope: "the package layout create_workflow instructs for a generated workflow: where phase prompts, transition tools, gates and phase methods live. Prompts and the example carry the instruction; the validator checks the layout in one always-on mode and only ever warns"
related_prds:
  - PRD-262 # Canonical package authoring
  - PRD-263 # Patch-oriented repair (proposed; depends on small files)
  - PRD-272 # A structured phase plan (the design-time half of this)
  - PRD-273 # create_workflow tool surface audit
  - PRD-276 # One validation mode, advisory
tags:
  - create_workflow
  - authoring
  - workflows
---

> **Reverted on 2026-11-30: the owner reset `src/agenthicc/workflows/create_workflow/` to its state at commit ab27d2d0 (before PRD-271, 272, 273 and 276), so none of the behaviour below is in the tree. Kept as history.**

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
`create_workflow` itself already uses today.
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

So no engine change is needed. The change is to the instructions, the example
the author copies, and layout warnings in the validator.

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

These are reasons to ask for the split and to warn when it is missing. They are
not reasons to reject a package (section 3.4).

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

### 3.3 The example the author copies

`show_workflow_template` returns the split package (a mapping of path to source)
instead of one 627-line file. An author copies what it is shown, so the example
matters as much as the prose.

### 3.4 Layout validation: one mode, warnings only

The owner's decision (2026-11-29):

- The layout is **always** checked. There is one mode and it is the default;
  there is no lenient mode to opt into and no stricter one to opt into.
- A layout finding is **always a warning, never an error.** It cannot reject a
  package, block publication or send the author back to regenerate.
- `runner.py` must still be present. That is the existing entry-point rule and
  stays an error, as today; it is not a layout finding.
- Generated workflows do not go through CI and are not expected to. The check
  runs where validation already runs: inside `create_workflow`.

Warnings, reported under their own `layout` category:

| Condition | Warning |
|---|---|
| A phase declared in the plugin's `phases` has no module of its own | Names the phase and the file it was expected in |
| `runner.py` defines phase prompts, transition-tool factories or gates that belong to a phase | Names the definitions to move |
| A file is large (proposed: `runner.py` over 600 lines, any file over 800) | Names the file and its largest definitions |

The validation report already goes to the validating agent, so a warning is
advice it can act on in the same run or pass on in the summary. Whether it
acts is its choice.

**Scope of "one mode".** The owner has confirmed it applies to the whole
validator, not only to these layout checks. That change is PRD-276; the layout
checks here are reported through it.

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

1. No prompt, guide, example or tool output in `create_workflow` tells the
   author to put phases, tools or prompts in `runner.py`. They tell it to write
   each phase in its own module that `runner.py` imports.
2. The generation prompt no longer prescribes chunked appends to `runner.py`.
3. `show_workflow_template` returns the multi-file package, and it produces no
   layout warning.
4. `runner.py` remains the required entry point.
5. The layout checks run on every validation, with no flag to turn them on or
   off.
6. A package that puts everything in one 4,000-line `runner.py` validates and
   publishes, with layout warnings in its report.
7. No layout finding can make a validation result fail. A test asserts that the
   `layout` category is only ever `pass` or `warning`.
8. `make_youtube_short` and every built-in workflow load exactly as before.

## 6. Decisions

Decided by the owner on 2026-11-29:

| Question | Decision |
|---|---|
| Validate the layout? | Yes, always |
| How many modes? | One. It is the default; nothing to opt into |
| Can a layout finding fail validation? | No. Warnings only |
| Do generated workflows run in CI? | No, and they are not expected to |
| Is `runner.py` still required? | Yes |
| Does "one mode, warnings only" cover the whole validator? | Yes: PRD-276 |

Still open:

| Decision | Options | Recommendation |
|---|---|---|
| Size numbers for the warning | 600 and 800 lines; or others | Start there; they only warn |
| Prompts in the phase module or in `contract.py`? | With the phase; or all together | With the phase: a prompt changes with its tools |
| Migrate `make_youtube_short`? | Leave; or a follow-up authoring run | Leave. It is the owner's workflow |

## 7. Risks

| Risk | Mitigation |
|---|---|
| The model ignores the instruction and the warnings | Accepted by design: warnings advise, they do not block. The example shows the split layout |
| Warnings become noise and hide real errors | A separate `layout` category, listed after errors; one line per finding |
| More files means more `write_file` calls | Fewer in total than the chunked appends they replace, and each is independent |
| Circular imports between `runner.py` and phase modules | Phase modules receive the runner as an argument and import `state.py`, never `runner.py`; the example shows it |

## 8. Not verified

- How a live model responds to the new instructions. The experiment in 2.3
  proves the layout is accepted, not that a model will produce it.
- The split experiment used the three-phase template. A workflow with
  cross-phase gates may need shared helpers in a `gates.py`; the contract allows
  it but no example was built.
- Whether `make_youtube_short` passes today's validation, in any layout.

## 9. Implementation record

Implemented as version 0.4.0, on top of PRD-273, in one commit.

### 9.1 What shipped

| Item | Where |
|---|---|
| The layout contract stated to the author (`runner.py` entry point, `state.py`, `contract.py`, `phases/<phase>.py` exporting `PROMPT`, `make_tools`, `run`, optional `gate`); the "same file" wording and the chunked `append_file` procedure are gone; generation writes whole modules, `runner.py` last | `src/agenthicc/workflows/create_workflow/prompts.py` |
| `show_workflow_template()` returns the seven-file package (`files`, `write_order`); `describe_runner_pattern()` returns `package_layout` and `phase_module_interface`; the two large built-in runners are no longer offered as layouts to copy | `create_workflow/inspection_tools.py`, `create_workflow/template.py` |
| Always-on, warnings-only layout check: missing phase module, phase prompts / transition-tool factories / gates left in `runner.py`, `runner.py` over 600 lines, any file over 800 (with its largest definitions). `layout_status` returns only `pass` or `warning` | `create_workflow/layout.py` |
| The check runs on every validation, including the static-only report, as the `layout` category and `evidence["layout"]`; findings go into `warnings` with a `layout:` prefix and are added after every other warning. `STABLE_PROMPT_NAMES` is shared with the existing cache-contract check | `create_workflow/validation.py` |
| Documentation | `docs/guides/workflows.md`, `docs/guides/custom-workflows-and-config.md`, `skills/authoring-workflows/SKILL.md`, `README.md`, `llms.txt`, `llms-full.txt`, `CHANGELOG.md` |

### 9.2 Tests

`tests/unit/test_create_workflow_layout.py` (new; 54 cases in total in that run) covers
the prompts and tool output, the template (interface, no runner import, no
finding, validates with no warning), each warning, the size limits, the static
report, a 4,000-line `runner.py` that validates and is approved and staged with
warnings, and that the `layout` category is only ever `pass` or `warning`.
`tests/workflow_templates.py` and `tests/fixtures/create_workflow/` supply the
package and the single-file layout. Existing create_workflow unit, integration
and e2e tests that assumed one `runner.py` template were updated.

### 9.3 Differences from the proposal

- The decided size numbers (600 and 800 lines) and prompts-with-the-phase were
  taken as recommended.
- The shipped template is a three-phase package of seven files, with
  `phases/__init__.py`; `gate()` appears in one phase only.
- The layout checks are one function over a mapping of path to source
  (`check_layout`), so PRD-276 can keep them when it rewrites the rest of the
  validator.

### 9.4 Not shipped

| Item | Reason |
|---|---|
| One advisory mode for the rest of the validator | PRD-276 |
| Migrating `make_youtube_short` | Decided: leave it |
| A shared `gates.py` example for cross-phase gates | Section 8: allowed by the contract, no example built |
| Any change to the loader, checkpoint format or phase lifecycle | Section 4 |

### 9.5 Not verified

- A live model's response to the new instructions.
- That `make_youtube_short` loads or validates: it is not in this repository
  and was not run. The loader is unchanged, and the built-in workflows' tests
  that were run are listed in the commit report.
- Windows.
