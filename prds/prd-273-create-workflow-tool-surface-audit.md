---
title: "PRD-273: Bring the create_workflow Tool Surface Up to Date"
status: Proposed
version: 0.1.0
created: 2026-11-29
scope: "an audit of every tool and prompt create_workflow gives its authoring agent, against the live API, with the fixes each finding needs"
related_prds:
  - PRD-258 # Record-only transition tools
  - PRD-262 # Canonical package authoring
  - PRD-263 # Patch-oriented repair (proposed)
  - PRD-271 # One module per phase
  - PRD-272 # Editable phase plans
tags:
  - create_workflow
  - authoring
  - tools
---

# PRD-273 — create_workflow tool surface audit

## 1. Method

Every inspection tool was called and its output compared with the live API.
The prompts were read against the tools actually handed to each phase. Measured
on `main` at `750d00b`.

## 2. What is up to date

Recorded first, because the reference tools are in good shape and should not be
"fixed".

| Tool | Checked against | Result |
|---|---|---|
| `describe_phasespec` | The 20 fields of `PhaseSpec` | All 20 documented |
| `list_tool_capabilities` | The 9 members of `ToolCapability` | All 9 listed |
| `list_agent_roles` | `PhaseRole` | All 8 roles, with their default capabilities |
| `show_workflow_template` | `validate_workflow_file`, strict authored mode | Passes every category |
| `describe_transition_tool_pattern` | PRD-258's record-only contract | Consistent |
| Every inspection tool | Named in the runner's design prompt | All 13, plus the 2 snapshot tools |

## 3. Findings

### F1. The plugin declares a second, stale copy of every phase prompt

`definition.py` gives each `PhaseSpec` a `system_prompt_override`.
`CreateWorkflowRunner` does not send those: it uses its own constants
(`_DESIGN_PROMPT`, `_GENERATE_PROMPT`, …). The two copies have drifted:

| Topic | `definition.py` | `runner.py` (what the model gets) |
|---|---|---|
| Completion tool | `mark_generation_complete(summary, path)` | `mark_generation_complete(summary)`, "no path" |
| Lifecycle tools | Not mentioned | `describe_phase_lifecycle()`, `show_phase_lifecycle_template()` |
| Session tools | Not mentioned | `describe_authoring_session()`, `explain_authoring_tool_access()` |

The real tool takes one argument (`phase_tools.py`). The declared prompt is
wrong, and it is the copy a reader of the plugin, or any surface that shows
phase metadata, sees.

**Fix:** one source. The plugin's `PhaseSpec` prompts are built from the same
constants the runner sends, or are reduced to one line that says the runner owns
the prompt. A test asserts they cannot differ.

### F2. A tool is advertised in a phase where it cannot be used

`validate_workflow_cache_contract(path)` validates a package on disk.

- The design prompt lists it. In the design phase no file exists, by rule.
- The generation phase, where files exist, does not get it: generation keeps
  only inspection tools whose capability set is exactly `{read}`, and this tool
  is `{read, execute}`. 12 of 13 are offered; this is the one dropped.

So the author is told about a self-check it can never run before handing over.

**Fix:** offer it in generation (it only reads and imports the author's own
pending package, which validation does anyway), and remove it from the design
prompt. With PRD-271 it becomes the way to check one phase module at a time.

### F3. Two tools return the same 27,000 characters

`show_workflow_template()` and `show_example_workflow()` (default style) return
identical source. The design prompt recommends both. An author that follows the
prompt spends the tokens twice.

**Fix:** keep `show_workflow_template` for the runner layout;
`show_example_workflow` keeps only what is different (the declarative style, or
a second, contrasting example).

### F4. The snapshot tools are selected by position

`runner.py` appends the two session tools with
`make_inspection_tools(snapshot=...)[-2:]`, in both the design and generation
phases. Adding a tool to the end of that list would silently swap what is
offered.

**Fix:** return them by name (a second factory, or a mapping).

### F5. Generation can write but cannot edit, move or delete

The generation phase has `write_file`, `append_file`, `make_directory` and
`read_file` (`workflows/authoring/scoped_tools.py`).

| Missing | Consequence |
|---|---|
| Replace or patch within a file | Any fix is a whole-file rewrite. PRD-263 proposes this and is still "Proposed" |
| Delete a file | A module written by mistake, or made obsolete by a redesign, stays in the published package |
| Move or rename | Restructuring means rewrite plus an orphan |
| List the package | The author cannot see what is on disk without reading files it already knows the names of |

**Fix:** add scoped `replace_in_file`, `delete_file` and `list_files` to the
authoring root, with the same ownership check the writers use. This is the
tooling half of PRD-263 and a prerequisite for repairing one phase module
(PRD-271).

### F6. The layout guidance is out of date with what the loader accepts

Covered in full by PRD-271: `_RUNNER_GUIDE` says to write the runner "INSIDE THE
SAME FILE", the generation prompt prescribes chunked appends to `runner.py`, the
template is one 627-line file, and the reference implementations named by
`describe_runner_pattern` are 1,107 and 2,081 lines. The loader and validator
already accept multi-module packages (measured in PRD-271, section 2.3).

### F7. No guidance on runtime plans

Covered by PRD-272: nothing in the tool surface describes `goal_flow`'s editable
plan, so an author who needs one has to discover and re-implement it.

### F8. The validator has no notion of size

`validation.py` checks contracts, not shape. The only limits are 1,000,000 bytes
per file and 4,000,000 per package (`authoring.py`). A 4,180-line `runner.py`
is 182 KB and passes. Recorded as a fact, not a defect: the owner has decided
the layout is guided by prompts and not enforced (PRD-271, section 3.4). No
change proposed.

### F9. The user guide documents the procedure being replaced

`docs/guides/workflows.md` describes the chunked `runner.py` write as intended
behaviour, and `docs/guides/custom-workflows-and-config.md` shows a layout of
`runner.py` plus an optional `tools.py`. Both change with PRD-271.

## 4. Order

| Step | Finding | Depends on |
|---|---|---|
| 1 | F1, F3, F4 | Nothing. Small, independent |
| 2 | F2 | Nothing |
| 3 | F5 | Nothing; unblocks PRD-263 and PRD-271's repair |
| 4 | F6, F9 | PRD-271 |
| 5 | F7 | PRD-272 Part B |

Steps 1 to 3 are worth doing even if PRD-271 and PRD-272 are declined.

## 5. Acceptance criteria

1. One definition of each phase prompt; a test fails if the plugin's declared
   prompt and the runner's sent prompt disagree.
2. Every tool named in a phase's prompt is in that phase's tool list, and every
   tool in the list that the author should use is named. A test builds each
   phase's tool list and checks the prompt against it.
3. No two inspection tools return the same payload.
4. The session tools are selected by name.
5. The generation phase can replace text in a file, delete a file and list the
   package, each refused outside the run's own authoring root.
6. The existing reference checks in section 2 are kept as tests, so the tools
   that are current stay current: `PhaseSpec` fields, capabilities and roles are
   compared with the live types.

## 6. Not verified

- Whether `definition.py`'s declared prompts are displayed anywhere to a user.
  They are not what the runner sends to the model; where else they surface was
  not traced.
- The browser tool descriptions (`describe_cloakbrowser_tools`,
  `describe_playwright_tools`) were called and returned data, but their content
  was not compared with the live browser tool schemas.
- The validation and summary phases' tool lists were read, not exercised.
- No authoring run was performed for this audit.
